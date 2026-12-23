from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID

from scripts.database import audit_access_review_legacy_configuration as audit
from services import access_review_configuration_storage as storage
from services.access_review_v1 import setup, rigel_test, settings
from tests.unit.access_review_configuration_repository_test import sample


class LegacyConfigurationAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.identifier='12345678123456781234567812345678'

    def write(self,home,payload=None):
        (home/'config').mkdir(parents=True)
        for name,value in (sample() if payload is None else payload).items():
            if value is not None:
                (home/'config'/f'{name}.json').write_text(json.dumps(value),encoding='utf-8')

    def test_collection_and_recovery_counted_without_master_or_documents(self):
        home=self.root/'runtime/c'/self.identifier
        self.write(home)
        self.write(self.root/'runtime/e'/self.identifier/'w/home',{'auditorias':{'tentativas':1}})
        self.write(self.root)
        (home/'PRIVATE_DOCUMENT.docx').write_bytes(b'PRIVATE_SECRET')
        before={p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        original=audit.simulation.source.read_bytes
        def read(path):
            self.assertIn(path.name,[f'{name}.json' for name in storage.SOURCES])
            self.assertNotEqual(path.parent,self.root/'config')
            return original(path)
        with patch.object(audit.simulation.source,'read_bytes',side_effect=read):
            report=audit.inspect(self.root,[(self.identifier,'completed',None)],[str(UUID(self.identifier))])
        self.assertEqual(report['ids_uuid_distintos'],1)
        self.assertEqual(report['configuracoes_anteriores']['execucoes_com_configuracao_da_coleta'],1)
        self.assertEqual(report['configuracoes_anteriores']['execucoes_com_configuracao_de_recuperacao'],1)
        self.assertEqual(report['fontes_presentes_nas_copias']['auditorias'],2)
        self.assertNotIn('PRIVATE',json.dumps(report))
        self.assertEqual(before,{p:p.read_bytes() for p in before})

    def test_missing_copies_are_not_filled_from_current_configuration(self):
        self.write(self.root)
        report=audit.inspect(self.root,[(self.identifier,'running',None)],[])
        self.assertEqual(report['jobs_ativos_observados'],1)
        self.assertEqual(report['configuracoes_anteriores']['execucoes_sem_configuracao_identificada'],1)
        self.assertEqual(sum(report['fontes_presentes_nas_copias'].values()),0)

    def test_unsafe_pointers_not_followed_and_job_aliases_counted(self):
        pointers=['../'+self.identifier, 'C:/PRIVATE/'+self.identifier,
                  '//PRIVATE/share/'+self.identifier, 'runtime/c/another', {'PRIVATE':'secret'}]
        jobs=[(self.identifier,'failed',p) for p in pointers]
        jobs.append((str(UUID(self.identifier)),'failed',None))
        jobs.append(('PRIVATE_INVALID','failed',None))
        report=audit.inspect(self.root,jobs,[])
        self.assertEqual(report['configuracoes_anteriores']['ponteiros_nao_examinados'],len(pointers))
        self.assertEqual(report['ids_com_mais_de_um_job'],1)
        self.assertEqual(report['ids_invalidos'],{'ids_jobs_nao_uuid':1})
        self.assertNotIn('PRIVATE',json.dumps(report))

    def test_present_null_duplicate_fields_and_reparse_rejected(self):
        home=self.root/'runtime/c'/self.identifier
        self.write(home)
        path=home/'config/auditorias.json'
        for raw in ('null','{"tentativas":1,"tentativas":2}','{"PRIVATE":true}'):
            path.write_text(raw)
            with self.assertRaises((ValueError,audit.repository.ConfigurationStoreError)):
                audit.candidate(self.root,home)
        with patch.object(storage,'_guard_path',side_effect=audit.repository.ConfigurationStoreError()):
            with self.assertRaises(audit.repository.ConfigurationStoreError):audit.candidate(self.root,home)

    def test_changed_bytes_not_confirmed(self):
        home=self.root/'runtime/c'/self.identifier
        self.write(home)
        first=audit.simulation.capture(home)
        changed=dict(first,auditorias=b'{"tentativas":3}')
        with patch.object(audit.simulation,'capture',side_effect=[first,changed]):
            self.assertEqual(audit.candidate(self.root,home),('alterada',None))

    def test_sql_queries_only_metadata_in_readonly_transaction(self):
        connection=MagicMock()
        connection.__enter__.return_value=connection
        cursor=connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value=(True,True,False,False)
        cursor.fetchall.side_effect=[[(self.identifier,'completed',None)],[(self.identifier,)]]
        with patch('services.operational_postgres.connect_collector',return_value=connection) as connect, \
                patch('services.operational_postgres._identity'):
            jobs,executions,schemas=audit.read_history()
        connect.assert_called_once_with(read_only=True)
        queries=[call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn('READ ONLY',queries[0])
        self.assertTrue(all(q.startswith(('SELECT','SET')) for q in queries))
        self.assertIn("payload::jsonb->'meta'->'collection_home'",' '.join(queries))
        self.assertEqual(len(jobs),1)
        self.assertEqual(executions,[self.identifier])
        self.assertFalse(schemas['schema_configuracao_principal_presente'])

    def test_main_failure_is_sanitized(self):
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(storage,'enabled',side_effect=RuntimeError('PRIVATE_SECRET')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main(),1)
        self.assertNotIn('PRIVATE',output.getvalue())
        self.assertFalse(json.loads(output.getvalue())['backend_alterado'])

    def test_sql_setup_does_not_create_legacy_configuration(self):
        home=self.root/'new'
        with patch.object(storage,'enabled',return_value=True),patch.object(storage,'snapshot') as snapshot:
            setup.initialize(home)
        snapshot.assert_called_once_with(home)
        self.assertEqual(list((home/'config').iterdir()),[])

    def test_sql_setup_fails_before_creating_directories(self):
        home=self.root/'new'
        with patch.object(storage,'enabled',return_value=True), \
                patch.object(storage,'snapshot',side_effect=audit.repository.ConfigurationStoreError()):
            with self.assertRaises(audit.repository.ConfigurationStoreError):setup.initialize(home)
        self.assertFalse(home.exists())

    def test_inactive_setup_preserves_legacy_examples(self):
        with patch.object(storage,'enabled',return_value=False):setup.initialize(self.root)
        self.assertTrue((self.root/'config/auditorias.json').is_file())

    def test_rigel_helper_does_not_create_legacy_configuration_when_sql_selected(self):
        home=self.root/'new'
        with patch.object(settings,'DATA_ROOT',home),patch.object(storage,'enabled',return_value=True), \
                patch.object(storage,'snapshot') as snapshot:
            self.assertEqual(rigel_test.prepare(self.root),home)
        snapshot.assert_called_once_with(home)
        self.assertFalse(home.exists())


if __name__=='__main__':unittest.main()
