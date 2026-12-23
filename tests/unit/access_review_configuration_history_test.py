from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import rehearse_access_review_configuration_history as history
from tests.unit.access_review_configuration_repository_test import sample


FIRST='12345678123456781234567812345678'
SECOND='22345678123456781234567812345678'


class HistoryConfigurationTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.jobs=[(FIRST,'completed',None),(SECOND,'failed',None)]
        self.schemas={'schema_configuracao_principal_presente':False,
                      'schema_configuracao_execucao_presente':False}

    def write(self,home,payload=None):
        (home/'config').mkdir(parents=True)
        for name,value in (sample() if payload is None else payload).items():
            if value is not None:(home/'config'/f'{name}.json').write_text(json.dumps(value))

    def bundle(self):
        return {'version':1,'records':[
            {'execution_id':FIRST,'origin':'legacy_copy','payload':sample()},
            {'execution_id':SECOND,'origin':'legacy_missing','payload':None}]}

    def test_known_and_missing_are_distinct_without_invented_current_values(self):
        self.write(self.root/'runtime/c'/FIRST)
        self.write(self.root)
        bundle=history.collect(self.root,self.jobs,[FIRST])
        self.assertEqual(bundle,self.bundle())
        public=json.dumps(history.summary(bundle))
        self.assertNotIn('PRIVATE',public)
        self.assertNotIn(FIRST,public)
        self.assertEqual(history.summary(bundle)['configuracoes_ausentes_identificadas'],1)

    def test_different_copies_are_not_merged_or_selected_arbitrarily(self):
        self.write(self.root/'runtime/c'/FIRST)
        changed=sample();changed['auditorias']['tentativas']=3
        self.write(self.root/'runtime/e'/FIRST/'w/home',changed)
        with self.assertRaises(history.repository.ConfigurationStoreError):history.collect(self.root,self.jobs,[])

    def test_equal_copies_count_as_one_configuration(self):
        self.write(self.root/'runtime/c'/FIRST)
        self.write(self.root/'runtime/e'/FIRST/'w/home')
        self.assertEqual(history.collect(self.root,self.jobs,[]),self.bundle())

    def test_active_job_aliases_or_unsafe_pointer_block_freeze(self):
        cases=[[(FIRST,'queued',None)],[(FIRST,'running',None)],
               [(FIRST,'failed',None),(FIRST,'completed',None)],
               [(FIRST,'failed','../'+FIRST)],[(FIRST,'failed','C:/PRIVATE/'+FIRST)],
               [(FIRST,'failed','runtime/c/'+FIRST+'\x00')]]
        for jobs in cases:
            with self.subTest(jobs=jobs),self.assertRaises(history.repository.ConfigurationStoreError):
                history.collect(self.root,jobs,[])

    def test_bad_or_changing_copy_is_not_downgraded_to_missing(self):
        self.write(self.root/'runtime/c'/FIRST)
        (self.root/'runtime/c'/FIRST/'config/auditorias.json').write_text('null')
        with self.assertRaises(history.repository.ConfigurationStoreError):history.collect(self.root,self.jobs,[])
        with patch.object(history.audit,'candidate',return_value=('alterada',None)):
            with self.assertRaises(history.repository.ConfigurationStoreError):history.collect(self.root,self.jobs,[])

    def test_invalid_origin_payload_combinations_and_duplicate_ids_rejected(self):
        original=self.bundle()
        for key,value in [('origin','sql'),('payload',sample())]:
            bundle=deepcopy(original);bundle['records'][1][key]=value
            with self.assertRaises(history.repository.ConfigurationStoreError):history.validate(bundle)
        bundle=deepcopy(original);bundle['records'].append(bundle['records'][0])
        with self.assertRaises(history.repository.ConfigurationStoreError):history.validate(bundle)

    def test_freeze_rechecks_metadata_files_and_never_overwrites(self):
        self.write(self.root/'runtime/c'/FIRST)
        frozen=self.root/'frozen.json'
        source=(self.jobs,[FIRST],self.schemas)
        with patch.object(history.storage,'enabled',return_value=False), \
                patch.object(history.audit,'read_history',return_value=source):
            report=history.freeze(frozen,root=self.root)
            self.assertEqual(history.read_bundle(frozen),self.bundle())
            with self.assertRaises(FileExistsError):history.freeze(frozen,root=self.root)
        self.assertTrue(report['copia_integral_relegida_confere'])

    def test_changed_source_metadata_aborts_before_creating_copy(self):
        frozen=self.root/'frozen.json'
        source=(self.jobs,[FIRST],self.schemas)
        with patch.object(history.storage,'enabled',return_value=False), \
                patch.object(history.audit,'read_history',side_effect=[source,([],[],self.schemas)]):
            with self.assertRaises(history.repository.ConfigurationStoreError):history.freeze(frozen,root=self.root)
        self.assertFalse(frozen.exists())

    def test_existing_sql_configuration_selection_blocks_source_freeze(self):
        with patch.object(history.storage,'enabled',return_value=True),patch.object(history.audit,'read_history') as read:
            with self.assertRaises(history.repository.ConfigurationStoreError):history.freeze(self.root/'copy')
        read.assert_not_called()

    def test_insert_rereads_full_rows_and_keeps_null_sql_revision(self):
        class Cursor:
            def __init__(self):self.rows={};self.last=None
            def execute(self,sql,params=None):
                if sql.startswith('INSERT'):
                    identifier,origin,raw=params
                    self.last=(identifier,1,origin,None,None if raw is None else json.loads(raw))
                    self.rows[identifier]=self.last
                else:self.last=None
            def fetchone(self):return self.last
            def fetchall(self):return list(self.rows.values())
        cursor=Cursor()
        history.insert_records(cursor,self.bundle())
        self.assertIsNone(cursor.rows[SECOND][4])
        self.assertTrue(all(row[3] is None for row in cursor.rows.values()))
        original=cursor.fetchall
        cursor.fetchall=lambda:[row for row in original() if row[0]!=FIRST]
        with self.assertRaises(history.repository.ConfigurationStoreError):history.insert_records(cursor,self.bundle())

    def test_rehearsal_checks_all_fingerprints_after_rollback(self):
        # Exercise the rehearsal boundary separately from DB row validation.
        class Cursor:
            def execute(self,*args):pass
        class Transaction:
            @contextmanager
            def cursor(self,write=False):yield Cursor()
        with patch.object(history,'read_bundle',return_value=self.bundle()), \
                patch.object(history,'insert_records') as insert, \
                patch.object(history.migration,'fingerprint',side_effect=[{'table':'before'},{'table':'before'}]):
            report=history.rehearse(Transaction(),self.root/'copy')
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_dados_executado'])
        insert.assert_called_once()
        with patch.object(history,'read_bundle',return_value=self.bundle()), \
                patch.object(history,'insert_records'), \
                patch.object(history.migration,'fingerprint',side_effect=[{'table':'before'},{'table':'after'}]):
            with self.assertRaises(history.repository.ConfigurationStoreError):history.rehearse(Transaction(),self.root/'copy')

    def test_real_rollback_wrapper_preserves_prior_rows_on_success_or_mid_batch_collision(self):
        original={'33345678123456781234567812345678':('33345678123456781234567812345678',1,'sql',2,sample())}
        class Collision(RuntimeError):sqlstate='23505'
        class Cursor:
            def __init__(self,db):self.db=db;self.last=None
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def execute(self,sql,params=None):
                if sql.startswith('SELECT current_database()'):
                    self.last=('sentinel_access_review_config_rehearsal_20261222_162523_031','sentinel_collector',5433)
                elif sql==history.repository.READ_SQL:self.last=(1,2,sample())
                elif sql.startswith('INSERT'):
                    identifier,origin,raw=params
                    if identifier in self.db.rows:raise Collision('PRIVATE')
                    self.last=(identifier,1,origin,None,None if raw is None else json.loads(raw))
                    self.db.rows[identifier]=self.last
            def fetchone(self):return self.last
            def fetchall(self):return list(self.db.rows.values())
        class Connection:
            autocommit=False
            def __init__(self,rows):self.initial=deepcopy(rows);self.rows=deepcopy(rows);self.rolled=0;self.closed=0
            def __enter__(self):raise AssertionError('Never enter commit-on-exit connection')
            def cursor(self):return Cursor(self)
            def rollback(self):self.rows=deepcopy(self.initial);self.rolled+=1
            def close(self):self.closed+=1
        for collision in (False,True):
            rows=deepcopy(original)
            if collision:rows[SECOND]=(SECOND,1,'sql',2,sample())
            db=Connection(rows)
            repo=history.migration.rehearsal_repository(
                'sentinel_access_review_config_rehearsal_20261222_162523_031',
                connection_factory=lambda **kwargs:db)
            def run():
                with repo.cursor(write=True) as cursor:history.insert_records(cursor,self.bundle())
            if collision:
                with self.assertRaises(history.repository.ConfigurationStoreError) as raised:run()
                self.assertEqual(raised.exception.code,'conflito')
            else:run()
            self.assertEqual(db.rows,rows)
            self.assertEqual((db.rolled,db.closed),(1,1))

    def test_historical_rehearsal_rejects_production_database(self):
        with self.assertRaises(history.repository.ConfigurationStoreError):
            history.migration.rehearsal_repository('sentinel')

    def test_native_wrapper_and_schema_do_not_offer_production_cutover_or_delete(self):
        root=history.ROOT
        sql=(root/'scripts/database/sql/056_access_review_configuration_provenance.sql').read_text()
        self.assertIn("origem_tipo='legacy_missing' AND origem_revisao IS NULL AND estado IS NULL",sql)
        self.assertNotIn('GRANT DELETE',sql)
        wrapper=(root/'scripts/database/rehearse_access_review_configuration_history.ps1').read_text()
        self.assertIn("$Database -cnotmatch '^sentinel_access_review_config_rehearsal_",wrapper)
        self.assertIn('-d $Database',wrapper)
        self.assertNotIn('-d sentinel ',wrapper)
        self.assertNotIn('Stop-ScheduledTask',wrapper)
        self.assertNotIn('Start-ScheduledTask',wrapper)

    def test_main_failure_does_not_export_ids_or_exception_text(self):
        with patch('scripts.database.postgresql_backup.runtime_guard',side_effect=RuntimeError('PRIVATE')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(history.main(['--freeze-to','PRIVATE']),1)
        self.assertNotIn('PRIVATE',output.getvalue())


if __name__=='__main__':unittest.main()
