from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import access_review_configuration_cutover as cutover
from scripts.database import edit_access_review_configuration as editor
from scripts.database import rehearse_access_review_configuration_cutover as native
from tests.unit import access_review_configuration_consumers_test as consumers
from tests.unit.access_review_configuration_repository_test import sample

FIRST='12345678123456781234567812345678'
SECOND='22345678123456781234567812345678'


class Model(consumers.Model):
    def __init__(self):
        super().__init__()
        self.metadata={'revision':7,'jobs':[[FIRST,'completed',None],[SECOND,'failed',None]],'executions':[FIRST]}
        self.corrupt_history=False

    @contextmanager
    def connection(self,*,read_only):
        self.reads.append(read_only)
        cursor=Cursor(self,read_only)
        yield cursor
        if self.fail_commit:raise RuntimeError('PRIVATE_COMMIT_ERROR')
        self.row,self.executions=cursor.row,cursor.executions


class Cursor(consumers.Cursor):
    def fetchall(self):return deepcopy(self.result)

    def execute(self,query,params=None):
        self.model.statements.append(query)
        if query.startswith('SELECT pg_advisory_xact_lock('):return
        if query.startswith('SELECT revisao FROM operacional.access_review_history_runtime'):
            self.result=(self.model.metadata['revision'],);return
        if query.startswith("SELECT id,state,payload::jsonb->'meta'"):
            self.result=deepcopy(self.model.metadata['jobs']);return
        if query.startswith('SELECT execution_id FROM operacional.access_review_executions'):
            self.result=[(value,) for value in self.model.metadata['executions']];return
        if query.startswith('SELECT count(*) FROM operacional.access_review_configuration_runtime'):
            self.result=(int(self.row is not None),);return
        if query.startswith('SELECT count(*) FROM operacional.access_review_execution_configuration'):
            self.result=(len(self.executions),);return
        if query==cutover.historical.READ_SQL:
            self.result=sorted((identity,row[0],row[3],row[1],row[2]) for identity,row in self.executions.items());return
        if query.startswith('INSERT INTO operacional.access_review_execution_configuration ') and len(params)==3:
            identity,origin,raw=params
            if identity in self.executions:raise RuntimeError('PRIVATE_DUPLICATE')
            value=None if raw is None else json.loads(raw)
            self.executions[identity]=(1,None,value,origin)
            self.result=(identity,1,origin,None,value)
            if self.model.corrupt_history and identity==SECOND:self.result=(identity,1,'legacy_copy',None,value)
            return
        super().execute(query,params)


class ConfigurationCutoverTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.model=Model()
        self.repo=cutover.repository.AccessReviewConfigurationRepository(connection_factory=self.model.connection)
        self.bundle={'version':1,'master':sample(),'metadata':deepcopy(self.model.metadata),
                     'history':{'version':1,'records':[
                         {'execution_id':FIRST,'origin':'legacy_copy','payload':sample()},
                         {'execution_id':SECOND,'origin':'legacy_missing','payload':None}]}}

    def test_complete_load_commits_master_and_every_historical_marker_together(self):
        cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        self.assertEqual(self.repo.read().payload,sample())
        self.assertEqual(len(self.model.executions),2)
        self.assertEqual(self.model.executions[SECOND],(1,None,None,'legacy_missing'))
        self.assertEqual(self.model.metadata,self.bundle['metadata'])
        self.assertNotIn('PRIVATE',json.dumps(cutover.summary(self.bundle)))

    def test_source_change_or_mid_load_error_rolls_back_both_tables(self):
        for corrupt,verify in ((False,False),(True,True)):
            self.model.corrupt_history=corrupt
            with self.assertRaises(cutover.repository.ConfigurationStoreError):
                cutover.apply(self.repo,self.bundle,verify_source=lambda:verify)
            self.assertIsNone(self.model.row)
            self.assertEqual(self.model.executions,{})

    def test_existing_or_changed_destination_is_never_overwritten(self):
        self.model.metadata['revision']+=1
        with self.assertRaises(cutover.repository.ConfigurationStoreError):
            cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        self.assertIsNone(self.model.row)
        self.model.metadata['revision']-=1
        cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        before=deepcopy((self.model.row,self.model.executions))
        with self.assertRaises(cutover.repository.ConfigurationStoreError):
            cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        self.assertEqual((self.model.row,self.model.executions),before)

    def test_marker_set_must_cover_all_source_ids_and_active_jobs_are_rejected(self):
        for mutate in (lambda b:b['history']['records'].pop(),
                       lambda b:b['metadata']['jobs'][0].__setitem__(1,'running')):
            broken=deepcopy(self.bundle);mutate(broken)
            with self.assertRaises(cutover.repository.ConfigurationStoreError):cutover.validate(broken)

    def test_frozen_source_roundtrip_never_overwrites_and_never_prints_private_values(self):
        path=self.root/'bundle.json'
        cutover.freeze(path,self.bundle)
        self.assertEqual(cutover.read_bundle(path),self.bundle)
        with self.assertRaises(FileExistsError):cutover.freeze(path,self.bundle)
        self.assertNotIn('PRIVATE',json.dumps(cutover.summary(self.bundle)))

    def selection_scope(self):
        from contextlib import ExitStack
        stack=ExitStack()
        for name,value in (('DATA_ROOT',self.root),('CONFIG_PATH',self.root/'selection.json'),
                           ('REQUIRED_PATH',self.root/'required.json')):
            stack.enter_context(patch.object(cutover.storage,name,value))
        stack.enter_context(patch.dict('os.environ',COMPUTERNAME='RIGEL',SENTINEL_RUNTIME_MODE='production'))
        return stack

    def test_selection_requires_integral_sql_and_unchanged_source(self):
        cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        with self.selection_scope():
            with self.assertRaises(cutover.repository.ConfigurationStoreError):
                cutover.select(self.repo,self.bundle,verify_source=lambda:False)
            self.assertEqual(list(self.root.iterdir()),[])
            cutover.select(self.repo,self.bundle,verify_source=lambda:True)
            self.assertTrue(cutover.storage.enabled())

    def test_partial_flag_failure_is_preserved_and_fails_closed(self):
        cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        original=Path.open
        def open_path(path,*args,**kwargs):
            if path.name=='selection.json' and args and args[0]=='xb':raise PermissionError('Synthetic')
            return original(path,*args,**kwargs)
        with self.selection_scope(),patch.object(Path,'open',open_path):
            with self.assertRaises(PermissionError):cutover.select(self.repo,self.bundle,verify_source=lambda:True)
            self.assertTrue(cutover.storage.REQUIRED_PATH.exists())
            self.assertFalse(cutover.storage.CONFIG_PATH.exists())
            with self.assertRaises(cutover.repository.ConfigurationStoreError):cutover.storage.enabled()

    def test_full_native_flow_uses_temporary_flags_edits_cas_and_preserves_snapshots(self):
        with self.selection_scope(),patch.object(native,'other_tables',return_value=[{'table':'unchanged'}]):
            result=native.exercise(self.repo,self.bundle,self.root,lambda:True)
        self.assertEqual(self.repo.read().revision,3)
        self.assertEqual(self.repo.read().payload,self.bundle['master'])
        self.assertTrue(result['edicao_por_revisao_e_conflito_concorrente_conferidos'])
        self.assertEqual(self.model.executions[FIRST][2],sample())

    def test_editor_no_change_and_stale_revision_do_not_write(self):
        cutover.apply(self.repo,self.bundle,verify_source=lambda:True)
        path=self.root/'edit.json';editor.export(self.repo,path)
        self.assertFalse(editor.apply(self.repo,path,1)['gravacoes_sql_executadas'])
        self.assertEqual(self.repo.read().revision,1)
        changed=sample();changed['auditorias']['tentativas']=3
        self.repo.save(changed,expected_revision=1)
        with self.assertRaises(cutover.repository.ConfigurationStoreError):editor.apply(self.repo,path,1)
        self.assertEqual(self.repo.read().payload,changed)

    def test_editor_requires_selected_sql_and_rejects_public_destination(self):
        with patch.object(editor.storage,'enabled',return_value=False), \
                patch('scripts.database.postgresql_backup.runtime_guard'),redirect_stdout(io.StringIO()) as output:
            self.assertEqual(editor.main(['--export-to','PRIVATE.json']),1)
        self.assertNotIn('PRIVATE',output.getvalue())
        with self.assertRaises(cutover.repository.ConfigurationStoreError):editor.assert_private(self.root/'public.json')

    def test_live_capture_compares_metadata_and_all_sources_twice(self):
        with patch.object(cutover.storage,'enabled',return_value=False), \
                patch.object(cutover.simulation,'read_sources',return_value=sample()), \
                patch.object(cutover.historical,'collect',return_value=self.bundle['history']):
            self.assertEqual(cutover.live_bundle(self.repo,root=self.root),self.bundle)
            changed=deepcopy(self.bundle['metadata']);changed['revision']+=1
            with patch.object(cutover,'metadata',side_effect=[self.bundle['metadata'],changed]):
                with self.assertRaises(cutover.repository.ConfigurationStoreError):cutover.live_bundle(self.repo,root=self.root)

    def test_editor_duplicate_fields_null_payload_and_unknown_fields_are_rejected(self):
        path=self.root/'edit.json'
        for raw in ('{"version":1,"revision":1,"revision":2,"payload":null}',
                    '{"version":1,"revision":1,"payload":null}',
                    '{"version":1,"revision":true,"payload":{}}'):
            path.write_text(raw)
            with self.assertRaises(cutover.repository.ConfigurationStoreError):editor.read_edit(path)

    def test_native_wrapper_never_stops_web_or_targets_production_for_ddl(self):
        script=(native.ROOT/'scripts/database/rehearse_access_review_configuration_cutover.ps1').read_text()
        self.assertIn("$database='sentinel_access_review_config_rehearsal_'",script)
        self.assertIn("'sentinel_admin','-d',$database",script)
        self.assertNotIn('Stop-ScheduledTask',script)
        self.assertNotIn('Disable-ScheduledTask',script)
        self.assertNotIn('-d sentinel ',script)
        self.assertNotIn('dropdb',script.lower())


if __name__=='__main__':unittest.main()
