from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_alertad_source as audit


class SourceAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_missing_files_are_not_created(self):
        path = self.root / 'absent' / 'capture.db'
        self.assertFalse(audit.inspect(path, 'capture')['presente'])
        self.assertFalse(path.parent.exists())

    def test_real_v2_schemas_read_without_changes(self):
        from services.alertad_v2.src.alertad_v2.journal import SqliteCaptureJournal
        from services.alertad_v2.src.alertad_v2.detection import EffectStore
        from services.alertad_v2.src.alertad_v2.integrated import IntegratedEffects
        from services.alertad_v2.src.alertad_v2.directory_tasks import DirectoryTasks, IntegratedDirectoryTasks
        from services.alertad_v2.src.alertad_v2.mailbox import CommandMailbox
        for index, (kind, store) in enumerate((('capture', SqliteCaptureJournal),
                ('effects', EffectStore), ('effects', IntegratedEffects),
                ('directory', DirectoryTasks), ('directory', IntegratedDirectoryTasks),
                ('commands', CommandMailbox))):
            with self.subTest(kind=kind, store=store.__name__):
                path = self.root / f'{index}.db'
                kwargs = {'create': True} if kind == 'commands' else {}
                with store(path, **kwargs):
                    pass
                before = path.read_bytes()
                result = audit.inspect(path, kind)
                self.assertTrue(result['leitura_confirmada'], result)
                self.assertEqual(path.read_bytes(), before)

    def test_real_v1_schema_and_mode(self):
        from services.alertad_v1.src.alertad.persistence import EventStore
        path = self.root / 'v1.db'
        EventStore(path, database_mode='dry_run')
        before = path.read_bytes()
        result = audit.inspect(path, 'v1')
        self.assertTrue(result['leitura_confirmada'], result)
        self.assertEqual(result['modo_declarado'], 'dry_run')
        self.assertEqual(before, path.read_bytes())

    def test_foreign_database_is_not_inspected(self):
        path = self.root / 'foreign.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE secret(value TEXT)')
            db.execute("INSERT INTO secret VALUES ('PRIVATE-CONTENT')")
            db.commit()
        result = audit.inspect(path, 'capture')
        self.assertFalse(result['leitura_confirmada'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertNotIn('secret', json.dumps(result))

    def test_authorizer_denies_payload_and_write(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE capture_events(payload_json TEXT)')
            db.set_authorizer(audit.authorize({'capture_events'}))
            for sql in ('SELECT payload_json FROM capture_events',
                        'DELETE FROM capture_events', 'ATTACH DATABASE ":memory:" AS other'):
                with self.assertRaises(sqlite3.DatabaseError):
                    db.execute(sql)

    def test_wal_committed_rows_are_visible_and_unknown_states_not_exported(self):
        path = self.root / 'v1.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA user_version=7')
            for table in audit.V1_TABLES:
                db.execute('CREATE TABLE "' + table + '" (key TEXT, value TEXT, status TEXT)')
            db.execute("INSERT INTO runtime_metadata VALUES ('database_mode','production',NULL)")
            db.execute("INSERT INTO deliveries VALUES ('secret-id', 'secret-value', 'PRIVATE-STATE')")
            db.commit()
            result = audit.inspect(path, 'v1')
            self.assertTrue(result['leitura_confirmada'], result)
            self.assertEqual(result['estados_declarados']['outros_ou_ausentes'], 1)
            self.assertNotIn('secret', json.dumps(result))
            self.assertNotIn('PRIVATE-STATE', json.dumps(result))

    def test_config_only_reports_flags_and_configured_candidates(self):
        config = self.root / 'environment.json'
        config.write_text(json.dumps({'alertad': {'enabled': True,
            'sqlite_path': str(self.root / 'v1.db')},
            'alertad_v2': {'enabled': True, 'state_dir': str(self.root / 'state')},
            'unrelated_secret': 'DO-NOT-EXPORT'}))
        result = audit.audit(config, environ={}, defaults=False)
        self.assertTrue(result['v1_habilitado_no_console'])
        self.assertTrue(result['v2_habilitado_no_console'])
        self.assertEqual(len(result['fontes']), 2)
        self.assertFalse(result['configuracao_efetiva_web_e_workers_comprovada'])
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertNotIn('DO-NOT-EXPORT', json.dumps(result))

    def test_read_budget_interrupts_query(self):
        path = self.root / 'slow.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA user_version=7')
            for table in audit.V1_TABLES:
                db.execute('CREATE TABLE "' + table + '" (key TEXT,value TEXT,status TEXT)')
            db.executemany('INSERT INTO deliveries VALUES (NULL,NULL,?)', [('pending',)] * 10000)
            db.commit()
        self.assertFalse(audit.inspect(path, 'v1', seconds=-1)['leitura_confirmada'])

    def test_relative_and_network_paths_refused(self):
        for path in (Path('relative.db'), Path('//server/share/file.db')):
            self.assertIn('codigo', audit.inspect(path, 'capture'))

    def test_hard_linked_sources_refused(self):
        path = self.root / 'original.db'
        path.write_bytes(b'private')
        os.link(path, self.root / 'linked.db')
        self.assertEqual(audit.inspect(path, 'v1')['codigo'], 'fonte_nao_regular_ou_compartilhada')

    def test_bad_configuration_fails_without_echoing_values(self):
        path = self.root / 'environment.json'
        path.write_text(json.dumps({'alertad_v2': {'enabled': True, 'state_dir': ['PRIVATE']}}))
        with self.assertRaisesRegex(audit.AuditError, '^caminho_configurado_invalido$'):
            audit.audit(path, environ={}, defaults=False)

    def test_light_counts_are_capped_and_done_is_recognized(self):
        path = self.root / 'bounded.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA user_version=7')
            for table in audit.V1_TABLES:
                db.execute('CREATE TABLE "' + table + '" (key TEXT,value TEXT,status TEXT)')
            db.executemany('INSERT INTO deliveries VALUES (NULL,NULL,?)',
                           [('done',)] * (audit.LIGHT_LIMIT + 5) + [('partial',)])
            db.commit()
        result = audit.inspect(path, 'v1', light=True)
        self.assertTrue(result['leitura_confirmada'], result)
        self.assertEqual(result['registros_por_tabela']['deliveries'], audit.LIGHT_LIMIT)
        self.assertEqual(result['tabelas_acima_limite_contagem'], ['deliveries'])
        self.assertEqual(result['estados_acima_limite_contagem'], ['done'])
        self.assertEqual(result['estados_declarados']['done'], audit.LIGHT_LIMIT)
        self.assertEqual(result['estados_declarados']['partial'], 1)
        self.assertEqual(result['estados_declarados']['outros_ou_ausentes'], 0)

    def test_capture_reads_counters_without_scanning_work_status(self):
        from services.alertad_v2.src.alertad_v2.journal import SqliteCaptureJournal
        path = self.root / 'capture.db'
        with SqliteCaptureJournal(path) as store:
            store._connection.execute("UPDATE queue_counters SET pending=123456 WHERE lane='recovery'")
        original = audit.authorize

        def no_done(tables):
            authorized = original(tables)
            def check(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_READ and first == 'work_items' and second == 'done':
                    return sqlite3.SQLITE_DENY
                return authorized(action, first, second, database, trigger)
            return check

        with patch.object(audit, 'authorize', no_done):
            result = audit.inspect(path, 'capture', light=True)
        self.assertTrue(result['leitura_confirmada'], result)
        self.assertEqual(result['pendencias_declaradas_nos_contadores'], {'recent': 0, 'recovery': 123456})
        self.assertTrue(result['contadores_nao_recontados_na_fila'])

    def test_sql_authorization_failure_reports_only_stage_and_fixed_code(self):
        path = self.root / 'v1.db'
        from services.alertad_v1.src.alertad.persistence import EventStore
        EventStore(path)
        original = audit.authorize

        def deny_status(tables):
            authorized = original(tables)
            def check(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_READ and second == 'status':
                    return sqlite3.SQLITE_DENY
                return authorized(action, first, second, database, trigger)
            return check

        with patch.object(audit, 'authorize', deny_status):
            result = audit.inspect(path, 'v1')
        self.assertFalse(result['leitura_confirmada'])
        self.assertEqual(result['codigo'], 'consulta_nao_autorizada')
        self.assertEqual(result['etapa'], 'estados')

    def test_busy_database_has_distinct_sanitized_code(self):
        path = self.root / 'busy.db'
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE secret(value TEXT)')
            db.commit()
            db.execute('BEGIN EXCLUSIVE')
            result = audit.inspect(path, 'v1')
            self.assertFalse(result['leitura_confirmada'])
            self.assertEqual(result['codigo'], 'banco_ocupado', result)
            db.rollback()


if __name__ == '__main__':
    unittest.main()
