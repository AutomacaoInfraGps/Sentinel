from contextlib import closing, redirect_stdout
import ast
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_access_review_source as audit


class AccessReviewSourceAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def databases(self):
        for filename, module, table in (('queue.sqlite3', 'persistence.py', 'jobs'),
                                         ('executions.sqlite3', 'notifications.py', 'audit_execution')):
            source = audit.ROOT / 'services/access_review_v1' / module
            tree = ast.parse(source.read_text(encoding='utf-8'))
            ddl = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                       and isinstance(node.value, str) and node.value.strip().startswith('CREATE TABLE IF NOT EXISTS ' + table + ' '))
            with closing(sqlite3.connect(self.root / filename)) as db:
                db.execute(ddl)
                db.commit()

    def job(self, state='completed', **changes):
        record = dict(id='PRIVATE_ID', created_at=1.0, status=state,
                      message='SECRET_MESSAGE', meta={'attribution': {'trigger': 'manual'}})
        record.update(changes)
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.execute('INSERT INTO jobs VALUES (?,?,?,?)', ('PRIVATE_ID', 1.0, state, json.dumps(record)))
            db.commit()

    def test_absent_sources_are_not_created_or_called_migrated(self):
        report = audit.audit(self.root)
        self.assertTrue(report['auditoria_confirmada'])
        self.assertFalse(report['fontes']['fila']['presente'])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(report['fontes_ausentes_nao_equivalem_a_migracao_concluida'])

    def test_real_schema_and_payload_consistency_counts_without_exports(self):
        self.databases()
        self.job()
        with closing(sqlite3.connect(self.root / 'executions.sqlite3')) as db:
            payload = {'execucao_id': 'PRIVATE_ID', 'status': 'SUCESSO', 'resumo': {'attribution': {'trigger': 'monthly'}}}
            db.execute('INSERT INTO audit_execution VALUES (?,?,?,?,?)',
                ('PRIVATE_ID', '2026-01-01T00:00:00+00:00', 'SUCESSO', json.dumps(payload), '2026-01-01T00:00:01'))
            db.commit()
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        report = audit.audit(self.root)
        self.assertTrue(report['auditoria_confirmada'], report)
        self.assertEqual(report['fontes']['fila']['identidade_json_confere_com_coluna'], 1)
        self.assertEqual(report['fontes']['execucoes']['origem_declarada']['monthly'], 1)
        self.assertEqual(report['fontes']['execucoes']['formatos_datas_colunas']['created_at'], {'sem_fuso': 1})
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertNotIn('SECRET', json.dumps(report))
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.root.iterdir()})

    def test_malformed_json_does_not_abort_read_or_expose_payload(self):
        self.databases()
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.execute('INSERT INTO jobs VALUES (?,?,?,?)', ('PRIVATE', 1.0, 'failed', 'SECRET_INVALID_JSON'))
            db.commit()
        report = audit.audit(self.root)
        self.assertTrue(report['auditoria_confirmada'], report)
        self.assertEqual(report['fontes']['fila']['payloads_invalidos_ou_nao_inspecionados'], 1)
        self.assertEqual(report['fontes']['fila']['identidade_json_confere_com_coluna'], 0)
        self.assertNotIn('SECRET', json.dumps(report))

    def test_unknown_state_is_only_counted_and_active_jobs_are_not_modified(self):
        self.databases()
        self.job('running', meta={'_automate': {}, 'attribution': {'trigger': 'monthly'}})
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.execute('INSERT INTO jobs VALUES (?,?,?,?)', ('other', 1.0, 'PRIVATE_STATE', '{}'))
            db.commit()
        result = audit.audit(self.root)
        report = result['fontes']['fila']
        self.assertEqual(report['jobs_ativos_declarados'], 1)
        self.assertEqual(report['estados_declarados']['outros'], 1)
        self.assertEqual(report['metadados_executor_externo']['automate'], 1)
        self.assertNotIn('PRIVATE_STATE', json.dumps(result))
        self.assertFalse(result['jobs_executados'])

    def test_column_payload_mismatch_is_reported_without_normalizing(self):
        self.databases()
        self.job(status='failed', id='other', created_at=2.0)
        report = audit.audit(self.root)['fontes']['fila']
        self.assertEqual(report['identidade_json_confere_com_coluna'], 0)
        self.assertEqual(report['status_json_confere_com_coluna'], 0)
        self.assertEqual(report['created_json_confere_com_coluna'], 0)

    def test_wrong_schema_returns_fixed_diagnostic(self):
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.execute('CREATE TABLE jobs (SECRET_COLUMN TEXT)')
            db.commit()
        report = audit.audit(self.root)
        self.assertFalse(report['auditoria_confirmada'])
        self.assertEqual(report['fontes']['fila']['diagnostico'], 'schema_incompativel')
        self.assertNotIn('SECRET_COLUMN', json.dumps(report))

    def test_authorizer_blocks_writes_attach_and_unrelated_tables(self):
        self.databases()
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.set_authorizer(audit.authorizer('jobs', {'id', 'created', 'state', 'payload'}))
            for sql in ('DELETE FROM jobs', "UPDATE jobs SET state='failed'", 'CREATE TABLE x(id)',
                        "ATTACH ':memory:' AS other", 'PRAGMA journal_mode=WAL'):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                    db.execute(sql)

    def test_confirmed_wal_rows_are_visible_without_checkpoint(self):
        self.databases()
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('INSERT INTO jobs VALUES (?,?,?,?)', ('PRIVATE', 1.0, 'queued', '{}'))
            writer.commit()
            self.assertTrue(Path(str(self.root / 'queue.sqlite3') + '-wal').exists())
            report = audit.audit(self.root)['fontes']['fila']
            self.assertEqual(report['registros'], 1)
            self.assertEqual(report['jobs_ativos_declarados'], 1)

    def test_cli_outputs_only_report(self):
        with redirect_stdout(StringIO()) as output:
            result = audit.main(['--root', str(self.root)])
        self.assertEqual(result, 0)
        self.assertTrue(json.loads(output.getvalue())['auditoria_confirmada'])

    def test_limits_are_reported_without_scanning_or_exporting_payload(self):
        self.databases()
        self.job()
        with patch.object(audit, 'MAX_ROWS', 0):
            report = audit.audit(self.root)
        self.assertFalse(report['auditoria_confirmada'])
        self.assertEqual(report['fontes']['fila']['diagnostico'], 'limite_leitura')
        with patch.object(audit, 'MAX_PAYLOAD', 1):
            row = audit.audit(self.root)['fontes']['fila']
        self.assertEqual(row['payloads_acima_limite_inspecao'], 1)
        self.assertEqual(row['payloads_json_objeto'], 0)


if __name__ == '__main__':
    unittest.main()
