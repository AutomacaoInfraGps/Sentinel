from copy import deepcopy
from contextlib import redirect_stdout
import io
import json
from uuid import UUID, uuid4
import unittest
from unittest.mock import patch

from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as configurations
from services import access_review_history_storage as history
from services.access_review_v1 import settings, runner
from tests.unit.access_review_configuration_repository_test import sample
from tests.unit import access_review_configuration_consumers_test as consumer_tests
from tests.unit import access_review_history_storage_test as history_tests
from scripts.database import rehearse_access_review_configuration_provenance as native


class ProvenanceRuntimeTest(unittest.TestCase):
    def setUp(self):
        fixture=consumer_tests.ConfigurationConsumersTest(methodName='runTest');fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.select()
        self.fixture=fixture
        self.repo,self.model,self.root=fixture.repo,fixture.model,fixture.root

    def test_legacy_copy_retry_and_recovery_preserve_origin_without_sql_revision(self):
        identifier,recovery=uuid4(),uuid4()
        self.model.executions[identifier.hex]=(1,None,sample(),'legacy_copy')
        changed=sample();changed['auditorias']['tentativas']=5
        self.repo.save(changed,expected_revision=1)
        original=self.repo.execution(identifier,pin=True)
        self.assertEqual((original.revision,original.origin),(None,'legacy_copy'))
        self.assertEqual(self.repo.execution(recovery,pin=True,source_identifier=identifier),original)
        self.assertEqual(self.model.executions[recovery.hex][3],'legacy_copy')
        self.assertEqual(settings.load_settings(self.root/'runtime/c'/identifier.hex)['tentativas'],2)
        self.assertEqual(settings.load_settings(self.root/'runtime/g'/recovery.hex/'l')['tentativas'],2)

    def test_missing_history_never_uses_current_configuration_or_creates_recovery(self):
        identifier,recovery=uuid4(),uuid4()
        self.model.executions[identifier.hex]=(1,None,None,'legacy_missing')
        before=deepcopy(self.model.executions)
        for call in (lambda:self.repo.execution(identifier),lambda:self.repo.execution(identifier,pin=True),
                     lambda:self.repo.execution(recovery,pin=True,source_identifier=identifier)):
            with self.assertRaises(repository.ConfigurationStoreError) as raised:call()
            self.assertEqual(raised.exception.code,'configuracao_historica_ausente')
        self.assertEqual(self.model.executions,before)

    def test_unknown_configuration_blocks_runner_before_changing_job_history(self):
        identifier=uuid4()
        self.model.executions[identifier.hex]=(1,None,None,'legacy_missing')
        with patch.object(runner,'JobStore') as store:
            with self.assertRaises(repository.ConfigurationStoreError):
                runner._run_access_review('somente_montagem',root=self.root,audit_ids=['linux'],execution_id=str(identifier))
        store.assert_not_called()

    def test_inconsistent_origin_rows_are_rejected(self):
        for row in ((1,None,sample(),'sql'),(1,2,sample(),'legacy_copy'),
                    (1,None,sample(),'legacy_missing'),(1,None,None,'legacy_copy'),
                    (1,2,sample(),'PRIVATE_INVALID')):
            with self.subTest(row=row[3]),self.assertRaises(repository.ConfigurationStoreError):
                repository._decode_execution(row)

    def test_source_snapshot_uses_shared_advisory_lock_without_update_grant(self):
        identifier=uuid4()
        self.repo.execution(identifier,pin=True)
        self.repo.execution(uuid4(),pin=True,source_identifier=identifier)
        self.assertIn(repository.EXECUTION_LOCK_SQL,self.model.statements)
        self.assertNotIn('FOR SHARE',' '.join(self.model.statements))


class ConfigurationRetentionTest(unittest.TestCase):
    def setUp(self):
        fixture=history_tests.AccessReviewHistoryStorageTest(methodName='runTest');fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture,self.root=fixture,fixture.root
        self.identifier=str(uuid4())
        self.value={'id':self.identifier,'status':'completed','created_at':1.0,
                    'meta':{'attribution':{'trigger':'manual','requester':'synthetic'}}}
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(fixture.fixture.path)) as db:
            db.execute('CREATE TABLE access_review_execution_configuration(execution_id TEXT PRIMARY KEY)')
            db.execute('INSERT INTO access_review_execution_configuration VALUES (?)',(self.identifier.replace('-',''),))
            db.commit()

    def session(self,root):
        from services.access_review_history_session import AccessReviewSession
        def factory(**kwargs):
            connection=self.fixture.factory(**kwargs)
            def purge(identifier):
                aliases=(identifier,str(UUID(identifier)))
                for table,field in (('access_review_jobs','id'),('access_review_executions','execution_id')):
                    if connection.db.execute(f'SELECT 1 FROM {table} WHERE {field} IN (?,?)',aliases).fetchone():
                        raise RuntimeError('Still linked')
                removed=connection.db.execute('DELETE FROM access_review_execution_configuration WHERE execution_id=?',(identifier,)).rowcount
                if getattr(self,'fail_purge',False):raise RuntimeError('Synthetic permission failure')
                return removed
            connection.db.create_function('purge_access_review_execution_configuration',1,purge)
            return connection
        return AccessReviewSession(connection_factory=factory,identity_validator=lambda c:None)

    def scope(self):
        from contextlib import ExitStack
        stack=ExitStack()
        stack.enter_context(patch.object(history,'enabled',return_value=True))
        stack.enter_context(patch.object(history,'connect',side_effect=self.session))
        stack.enter_context(patch.object(configurations,'DATA_ROOT',self.root))
        stack.enter_context(patch.object(configurations,'enabled',return_value=True))
        return stack

    def exists(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.fixture.fixture.path)) as db:
            return db.execute('SELECT count(*) FROM access_review_execution_configuration').fetchone()[0]

    def test_snapshot_and_history_are_removed_in_same_transaction(self):
        from services.access_review_v1.persistence import JobStore
        with self.scope():
            store=JobStore(self.root);store.save(self.value)
            with history.cleanup_transaction(self.root,self.identifier,self.value,None):pass
            self.assertIsNone(store.get(self.identifier))
        self.assertEqual(self.exists(),0)

    def test_snapshot_failure_rolls_back_history_deletion_and_snapshot_deletion(self):
        from services.access_review_v1.persistence import JobStore
        self.fail_purge=True
        with self.scope():
            store=JobStore(self.root);store.save(self.value)
            with self.assertRaises(history.AccessReviewHistoryError):
                with history.cleanup_transaction(self.root,self.identifier,self.value,None):pass
            self.assertEqual(store.get(self.identifier),self.value)
        self.assertEqual(self.exists(),1)

    def test_filesystem_failure_preserves_snapshot_and_history(self):
        from services.access_review_v1.persistence import JobStore
        with self.scope():
            store=JobStore(self.root);store.save(self.value)
            with self.assertRaises(PermissionError):
                with history.cleanup_transaction(self.root,self.identifier,self.value,None):raise PermissionError('Synthetic')
            self.assertEqual(store.get(self.identifier),self.value)
        self.assertEqual(self.exists(),1)

    def test_monthly_is_rejected_before_filesystem_and_keeps_snapshot(self):
        from services.access_review_v1.persistence import JobStore
        self.value['meta']['attribution']['trigger']='monthly'
        self.value['meta']['attribution']['requester']=None
        with self.scope():
            store=JobStore(self.root);store.save(self.value)
            with self.assertRaises(history.AccessReviewHistoryError):
                with history.cleanup_transaction(self.root,self.identifier,self.value,None):self.fail('No deletion')
        self.assertEqual(self.exists(),1)


class ProvenanceNativeGuardTest(unittest.TestCase):
    def test_production_database_rejected_before_native_connection(self):
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(native,'tracked') as read,redirect_stdout(io.StringIO()) as output:
            self.assertEqual(native.main(['--database','sentinel']),1)
        read.assert_not_called()
        self.assertFalse(json.loads(output.getvalue())['backend_producao_alterado'])

    def test_schema_restricts_delete_to_unlinked_uuid_and_grants_only_function_execution(self):
        sql=(native.ROOT/'scripts/database/sql/057_access_review_configuration_retention.sql').read_text()
        self.assertIn('SECURITY DEFINER SET search_path=pg_catalog',sql)
        self.assertIn('GRANT EXECUTE ON FUNCTION',sql)
        self.assertNotIn('GRANT DELETE',sql)
        self.assertIn("hashtextextended('sentinel/access-review/config/' || identifier,0)",sql)
        self.assertIn('FROM operacional.access_review_jobs WHERE id IN (identifier,canonical)',sql)
        self.assertIn('FROM operacional.access_review_executions WHERE execution_id IN (identifier,canonical)',sql)
        self.assertIn('FROM PUBLIC,sentinel_reader,sentinel_api',sql)

    def test_wrapper_clones_only_isolated_database_without_stopping_or_dropping(self):
        script=(native.ROOT/'scripts/database/rehearse_access_review_configuration_provenance.ps1').read_text()
        self.assertIn("$SourceDatabase -cnotmatch '^sentinel_access_review_config_rehearsal_",script)
        self.assertIn('--template=$SourceDatabase $database',script)
        self.assertIn('$database -ceq $SourceDatabase',script)
        self.assertNotIn('dropdb',script.lower())
        self.assertNotIn('Stop-ScheduledTask',script)
        self.assertNotIn('-d sentinel ',script)


if __name__=='__main__':unittest.main()
