import ast
from contextlib import closing, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_switch_firmware_inventory_source as audit

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)


def record(**changes):
    return dict(host='192.0.2.1', switch_name='PRIVATE_SWITCH', regional='PRIVATE_REGION',
        ip_address='192.0.2.1', model='PRIVATE_MODEL', current_version='PRIVATE_VERSION',
        checked_at_utc='2026-12-16T12:00:00+00:00', source='webui', **changes)


class SwitchFirmwareInventorySourceTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'inventory.sqlite3'
        # Use the real scheduler's DDL without importing or initializing it.
        tree = ast.parse((ROOT / 'services/switch_update_v01/scheduler.py').read_text(encoding='utf-8-sig'))
        ddl = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
            and isinstance(node.value, str) and 'CREATE TABLE IF NOT EXISTS switch_firmware_inventory (' in node.value)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute(ddl)
            connection.execute('CREATE TABLE unrelated_jobs (secret TEXT)')
            connection.execute("INSERT INTO unrelated_jobs VALUES ('PRIVATE_JOB_SECRET')")
            connection.execute('INSERT INTO switch_firmware_inventory (' + ','.join(audit.COLUMNS) +
                ') VALUES (' + ','.join('?' for _ in audit.COLUMNS) + ')', tuple(record().values()))
            connection.commit()

    def test_audits_actual_table_without_scheduler_jobs_cache_or_logical_writes(self):
        original = self.path.read_bytes()
        statements = []
        connect = sqlite3.connect
        def tracing(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection
        with patch.object(sqlite3, 'connect', side_effect=tracing):
            result = audit.audit(self.path)
        self.assertTrue(result['validacao_completa_confirmada'])
        self.assertEqual(result['registros'], 1)
        self.assertTrue(result['conteudo_estavel_entre_leituras'])
        self.assertFalse(result['tabelas_de_jobs_consultadas'])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertFalse(any('unrelated_jobs' in sql or sql.startswith(('INSERT ', 'UPDATE ', 'DELETE '))
                             for sql in statements))
        self.assertEqual(sum(sql.startswith('SELECT host,') for sql in statements), 2)

    def test_digest_is_stable_across_sqlite_order_but_preserves_every_text_value(self):
        first = record()
        second = dict(record(), host='192.0.2.2', checked_at_utc='2026-12-16T09:00:00-03:00')
        rows = [first, second]
        before = deepcopy(rows)
        digest = audit.summarize(rows, now=NOW)['digest_carga']
        self.assertEqual(digest, audit.summarize(rows[::-1], now=NOW)['digest_carga'])
        changed = deepcopy(rows)
        changed[0]['model'] += ' '
        report = audit.summarize(changed, now=NOW)
        self.assertNotEqual(digest, report['digest_carga'])
        self.assertEqual(report['campos_com_espacos_externos_preservados'], 1)
        self.assertEqual(rows, before)

    def test_invalid_records_never_get_a_reviewable_digest_and_do_not_leak_values(self):
        for changes in ({'host': ''}, {'current_version': ''}, {'checked_at_utc': '2026-12-16T12:00:00'},
            {'checked_at_utc': 'invalid'}, {'checked_at_utc': '2099-01-01T00:00:00Z'},
            {'model': None}, {'model': 3}, {'model': 'PRIVATE\x00'}, {'PRIVATE_UNKNOWN': 'PRIVATE_SECRET'}):
            rows = [dict(record(), **changes)]
            report = audit.summarize(rows, now=NOW)
            self.assertFalse(report['validacao_completa_confirmada'])
            self.assertNotIn('digest_carga', report)
            self.assertNotIn('PRIVATE', json.dumps(report))
        report = audit.summarize([record(), record()], now=NOW)
        self.assertIn('host_repetido', report['problemas_de_validacao'])
        self.assertNotIn('digest_carga', report)

    def test_changed_second_read_blocks_confirmation(self):
        changed = dict(record(), current_version='DIFFERENT')
        with patch.object(audit, 'read_inventory', side_effect=[([record()], {'banco_aberto': True}),
                ([changed], {'banco_aberto': True})]):
            with self.assertRaises(ValueError):
                audit.audit(self.path)

    def test_cli_missing_source_is_nonzero_sanitized_and_does_not_create_database(self):
        missing = Path(self.folder.name) / 'PRIVATE_MISSING.sqlite3'
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main(['--database', str(missing)]), 1)
        result = json.loads(output.getvalue())
        self.assertFalse(result['validacao_completa_confirmada'])
        self.assertFalse(missing.exists())
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_wal_committed_inventory_is_visible_without_checkpoint_or_job_reads(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.execute("UPDATE switch_firmware_inventory SET current_version='PRIVATE_NEW'")
            connection.commit()
            result = audit.audit(self.path)
            self.assertTrue(result['validacao_completa_confirmada'])
            self.assertEqual(result['digest_carga'], audit.summarize(
                [dict(record(), current_version='PRIVATE_NEW')])['digest_carga'])
            self.assertEqual(connection.execute('SELECT secret FROM unrelated_jobs').fetchone(), ('PRIVATE_JOB_SECRET',))


if __name__ == '__main__':
    unittest.main()
