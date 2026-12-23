from contextlib import contextmanager, ExitStack
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from flask import Flask
from services import access_review_configuration_storage as storage
from services import access_review_configuration_repository as repository
from services.access_review_v1 import settings, storage as documents, notifications, sharepoint_publication
from services.access_review_v1.automation.src.access_review_configuration import load_configuration
from tests.unit.access_review_configuration_repository_test import sample
from tests.unit.regional_access_repository_test import Cursor as BaseCursor, Model as BaseModel


class Model(BaseModel):
    def __init__(self):
        super().__init__()
        self.executions={}

    @contextmanager
    def connection(self,*,read_only):
        self.reads.append(read_only)
        cursor=Cursor(self,read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_ERROR')
        self.row,self.executions=cursor.row,cursor.executions


class Cursor(BaseCursor):
    def __init__(self,model,read_only):
        super().__init__(model,read_only)
        self.executions=deepcopy(model.executions)

    def execute(self,query,params=None):
        if query==repository.EXECUTION_LOCK_SQL:
            self.model.statements.append(query);return
        if query==repository.READ_SQL:
            self.model.statements.append(query); self.result=deepcopy(self.row); return
        if query==repository.EXECUTION_READ_SQL:
            self.model.statements.append(query); self.result=deepcopy(self.executions.get(params[0])); return
        if query.startswith('INSERT INTO operacional.access_review_execution_configuration '):
            if self.read_only:
                raise AssertionError('Write on readonly connection')
            self.model.statements.append(query)
            if params[0] in self.executions:
                self.result=None
            else:
                self.result=(1,params[1],json.loads(params[2]),params[3])
                self.executions[params[0]]=deepcopy(self.result)
            return
        super().execute(query,params)


class ConfigurationConsumersTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.model=Model()
        self.repo=repository.AccessReviewConfigurationRepository(connection_factory=self.model.connection)
        self.repo.initialize(sample())
        self.stack=ExitStack(); self.addCleanup(self.stack.close)
        for name,value in [('DATA_ROOT',self.root),('CONFIG_PATH',self.root/'selection.json'),
                           ('REQUIRED_PATH',self.root/'required.json')]:
            self.stack.enter_context(patch.object(storage,name,value))
        self.stack.enter_context(patch.dict('os.environ',COMPUTERNAME='RIGEL',SENTINEL_RUNTIME_MODE='production'))
        self.stack.enter_context(patch.object(storage,'AccessReviewConfigurationRepository',return_value=self.repo))

    def select(self):
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        storage.REQUIRED_PATH.write_text('{"version":1}')

    def test_selection_is_paired_and_wrong_runtime_or_partial_selection_fails_closed(self):
        self.assertFalse(storage.enabled())
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        with self.assertRaises(repository.ConfigurationStoreError):storage.enabled()
        self.select(); self.assertTrue(storage.enabled())
        for content in ('{"version":true}','{"version":1,"unknown":0}'):
            storage.REQUIRED_PATH.write_text(content)
            with self.assertRaises(repository.ConfigurationStoreError):storage.enabled()
        self.select()
        with patch.dict('os.environ',SENTINEL_RUNTIME_MODE='hml'):
            with self.assertRaises(repository.ConfigurationStoreError):storage.enabled()

    def test_master_settings_use_sql_and_defaults_do_not_mutate_snapshot(self):
        self.select()
        with patch.object(Path,'read_text',side_effect=AssertionError('No legacy config reads')):
            config=settings.load_settings(self.root)
            self.assertEqual(load_configuration(self.root/'config/linux.json'),sample()['linux'])
        self.assertEqual(config['tentativas'],2)
        self.assertEqual(config['areas'],sample()['auditorias']['areas'])
        self.assertIn('max_events',config)
        self.assertNotIn('max_events',self.repo.read().payload['auditorias'])

    def test_execution_config_is_pinned_across_master_update_and_retries(self):
        self.select(); identifier=uuid4()
        first=storage.prepare(self.root,identifier)
        home=documents.collection_home(self.root,str(identifier),None,0)
        changed=sample(); changed['auditorias']['tentativas']=5
        storage.save(changed,expected_revision=1)
        self.assertEqual(settings.load_settings(self.root)['tentativas'],5)
        self.assertEqual(settings.load_settings(home)['tentativas'],2)
        self.assertEqual(storage.prepare(self.root,identifier),first)
        self.assertEqual(documents.collection_home(self.root,str(identifier),None,0),home)
        self.assertFalse((home/'config/sharepoint.json').exists())
        self.assertEqual(len(self.model.executions),1)

    def test_recovery_uses_original_snapshot_not_current_master(self):
        self.select(); original,new=uuid4(),uuid4()
        first=storage.prepare(self.root,original)
        changed=sample(); changed['auditorias']['tentativas']=5
        storage.save(changed,expected_revision=1)
        self.assertEqual(storage.prepare(self.root,new,source_identifier=original),first)
        recovery=self.root/'runtime/g'/new.hex/'l'
        self.assertEqual(settings.load_settings(recovery)['tentativas'],2)

    def test_read_missing_execution_never_pins_and_existing_execution_does_not_need_current_row(self):
        identifier=uuid4()
        with self.assertRaises(repository.ConfigurationStoreError):self.repo.execution(identifier)
        self.assertEqual(self.model.executions,{})
        first=self.repo.execution(identifier,pin=True)
        self.model.row=None
        self.assertEqual(self.repo.execution(identifier),first)

    def test_first_pin_conflict_rereads_winner_without_overwriting(self):
        identifier=uuid4(); winner=sample(); winner['auditorias']['tentativas']=7
        original=Cursor.execute
        def execute(cursor,query,params=None):
            if query.startswith('INSERT INTO operacional.access_review_execution_configuration '):
                cursor.executions[identifier.hex]=(1,7,winner,'sql')
            return original(cursor,query,params)
        with patch.object(Cursor,'execute',execute):
            result=self.repo.execution(identifier,pin=True)
        self.assertEqual(result.revision,7)
        self.assertEqual(result.payload,winner)
        self.assertEqual(self.model.executions[identifier.hex][2],winner)

    def test_stale_export_is_never_used_as_fallback_and_not_overwritten(self):
        self.select(); identifier=uuid4(); storage.prepare(self.root,identifier)
        home=documents.collection_home(self.root,str(identifier),None,0)
        target=home/'config/auditorias.json'; target.write_text('{"tentativas":9}')
        self.assertEqual(settings.load_settings(home)['tentativas'],2)
        with self.assertRaises(repository.ConfigurationStoreError):
            documents.collection_home(self.root,str(identifier),None,0)
        self.assertEqual(target.read_text(),'{"tentativas":9}')

    def test_sql_failure_does_not_read_json_and_unknown_scope_is_rejected(self):
        self.select(); (self.root/'config').mkdir(); (self.root/'config/auditorias.json').write_text('{}')
        with patch.object(self.repo,'read',side_effect=repository.ConfigurationStoreError()):
            with self.assertRaises(settings.ConfigurationError):settings.load_settings(self.root)
        for root in (self.root/'other', self.root/'runtime/c'/uuid4().hex/'extra', self.root/'runtime/e'/uuid4().hex/'..'/'h'):
            with self.assertRaises(repository.ConfigurationStoreError):storage.read_optional(root,'auditorias')

    def test_http_cache_is_request_local_and_invalidated_by_writes(self):
        self.select(); app=Flask(__name__)
        with app.app_context():
            with app.test_request_context('/one'):
                self.assertEqual(settings.load_settings(self.root)['tentativas'],2)
                changed=sample(); changed['auditorias']['tentativas']=4
                storage.save(changed,expected_revision=1)
                self.assertEqual(settings.load_settings(self.root)['tentativas'],4)
            with app.test_request_context('/two'):
                self.assertEqual(settings.load_settings(self.root)['tentativas'],4)

    def test_legacy_and_optional_notifications_and_sharepoint_semantics_remain(self):
        (self.root/'config').mkdir(); (self.root/'config/auditorias.json').write_text('{"tentativas":3}')
        self.assertEqual(settings.load_settings(self.root)['tentativas'],3)
        self.assertIsNone(storage.read_optional(self.root,'sharepoint'))
        self.select()
        self.assertIsNone(sharepoint_publication.configuration(self.root))
        with patch.object(notifications,'DATA_ROOT',self.root), patch.object(notifications,'_connect') as connect:
            state=sample(); state['notifications']={'sino_habilitado':False}
            storage.save(state,expected_revision=1)
            self.assertEqual(notifications.load_access_review_notifications(authorized=True),[])
            connect.assert_not_called()

    def test_legacy_custom_cli_config_path_is_preserved_but_not_an_sql_fallback(self):
        path=self.root/'custom.json'; path.write_text('{"custom_legacy_value":true}')
        self.assertEqual(load_configuration(path),{'custom_legacy_value':True})
        self.select()
        with self.assertRaises(repository.ConfigurationStoreError):load_configuration(path)

    def test_present_null_optional_legacy_file_remains_invalid_not_absent(self):
        (self.root/'config').mkdir()
        (self.root/'config/sharepoint.json').write_text('null')
        with self.assertRaises(sharepoint_publication.PublicationError):sharepoint_publication.configuration(self.root)
        (self.root/'config/notifications.json').write_text('null')
        with patch.object(notifications,'DATA_ROOT',self.root), patch.object(notifications,'_connect') as connect:
            self.assertEqual(notifications.load_access_review_notifications(authorized=True),[])
        connect.assert_not_called()


if __name__=='__main__':unittest.main()
