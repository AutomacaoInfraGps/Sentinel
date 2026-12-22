import ast
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_switch_update_jobs_source as audit


class SwitchUpdateJobsSourceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'fixture.sqlite3'
        source = audit.ROOT / 'services/switch_update_v01/scheduler.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        ddl = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
               and isinstance(node.value, str) and node.value.strip().startswith('CREATE TABLE IF NOT EXISTS')]
        with closing(sqlite3.connect(self.path)) as db:
            for statement in ddl:
                db.execute(statement)
            db.commit()

    def insert(self, table, **changes):
        with closing(sqlite3.connect(self.path)) as db:
            values = {}
            for _, name, kind, required, default, pk in db.execute('PRAGMA table_info(' + table + ')'):
                if kind == 'INTEGER':
                    values[name] = 1 if name in ('max_attempts', 'attempt_number', 'id') else 0
                elif kind == 'BLOB':
                    values[name] = None
                elif name in audit.DATE_FIELDS.get(table, ()):
                    values[name] = '2026-12-17T12:00:00+00:00' if required else None
                else:
                    values[name] = 'PRIVATE'
            values.update(changes)
            db.execute('INSERT INTO ' + table + ' (' + ','.join(values) + ') VALUES (' +
                       ','.join('?' for _ in values) + ')', tuple(values.values()))
            db.commit()

    def test_real_schema_and_empty_tables_are_audited_without_importing_scheduler(self):
        with patch('builtins.__import__', wraps=__import__) as imports:
            report = audit.audit_database(self.path)
        self.assertTrue(report['auditoria_confirmada'])
        self.assertTrue(report['schema_compativel'])
        self.assertTrue(all(item['registros'] == 0 for item in report['tabelas'].values()))
        self.assertFalse(any('scheduler' in call.args[0] for call in imports.call_args_list))

    def test_counts_and_relationships_never_export_secrets_or_private_values(self):
        self.insert('scheduled_updates', id='PRIVATE_A', status='scheduled', credential_blob=b'SECRET_PRIVATE')
        self.insert('scheduled_updates', id='PRIVATE_B', status='failed', credential_blob=b'SECRET_PRIVATE', attempt_count=2)
        self.insert('switch_update_attempts', schedule_id='PRIVATE_A', status='running')
        self.insert('firmware_drafts')
        report = audit.audit_database(self.path)
        self.assertTrue(report['auditoria_confirmada'])
        self.assertEqual(report['jobs_agendados'], 1)
        self.assertEqual(report['jobs_com_blob_dpapi'], 2)
        self.assertEqual(report['jobs_finais_com_blob_retido'], 1)
        self.assertEqual(report['jobs_com_limites_tentativas_inconsistentes'], 1)
        self.assertEqual(report['tentativas_sem_agendamento'], 0)
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_unknown_status_is_counted_without_becoming_an_output_key(self):
        self.insert('scheduled_updates', status='STATUS_PRIVATE')
        report = audit.audit_database(self.path)
        self.assertEqual(report['tabelas']['scheduled_updates']['por_status_declarado'], {'outro_ou_ausente': 1})
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_missing_database_is_not_created_and_error_hides_path(self):
        missing = self.path.with_name('PRIVATE_MISSING.sqlite3')
        report = audit.audit_database(missing)
        self.assertFalse(report['auditoria_confirmada'])
        self.assertFalse(missing.exists())
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_schema_drift_is_not_silently_migrated_or_ignored(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('ALTER TABLE scheduled_updates ADD COLUMN PRIVATE_COLUMN TEXT')
            db.commit()
        report = audit.audit_database(self.path)
        self.assertFalse(report['auditoria_confirmada'])
        self.assertEqual(report['tabelas']['scheduled_updates']['colunas_desconhecidas'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_orphan_attempt_and_dates_preserve_unknowns_without_inference(self):
        self.insert('switch_update_attempts', status='failed', schedule_id='PRIVATE_ORPHAN',
                    started_at_utc='2026-12-17T12:00:00', finished_at_utc='PRIVATE_DATE')
        report = audit.audit_database(self.path)
        self.assertEqual(report['tentativas_sem_agendamento'], 1)
        dates = report['tabelas']['switch_update_attempts']['datas_por_formato']
        self.assertEqual(dates['started_at_utc'], {'sem_fuso': 1})
        self.assertEqual(dates['finished_at_utc'], {'invalido': 1})
        self.assertFalse(report['validacao_integral_para_migracao_afirmada'])

    def test_live_wal_is_read_without_requiring_checkpoint_or_rewriting_jobs(self):
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            writer.execute("INSERT INTO switch_update_attempts (schedule_id,attempt_number,started_at_utc,status) VALUES ('PRIVATE',1,'2026-12-17T12:00:00+00:00','running')")
            writer.commit()
            before = writer.execute('SELECT * FROM switch_update_attempts').fetchall()
            report = audit.audit_database(self.path)
            after = writer.execute('SELECT * FROM switch_update_attempts').fetchall()
        self.assertTrue(report['auditoria_confirmada'])
        self.assertEqual(report['tabelas']['switch_update_attempts']['registros'], 1)
        self.assertEqual(before, after)

    def test_authorizer_blocks_mutation_and_private_column_reads(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.set_authorizer(audit.authorize)
            for statement in ('DELETE FROM scheduled_updates', 'DROP TABLE firmware_drafts',
                              'SELECT username FROM scheduled_updates',
                              'SELECT host FROM firmware_drafts'):
                with self.assertRaises(sqlite3.DatabaseError):
                    db.execute(statement)


if __name__ == '__main__':
    unittest.main()
