"""Synchronization safety tests with no real SQL, network, collector or secrets."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import sync_server_connectivity as sync
from scripts.database import capture_server_connectivity as capture
from scripts.database.import_firewall_cache import ImportErrorSafe
from tests.unit.server_connectivity_import_test import NOW, Cursor, connection, frozen, catalog


def build(payload):
    payload['sha256_projecao'] = capture._hash(payload['observacoes'])
    payload['digest_carga'] = capture._hash({key: value for key, value in payload.items() if key != 'digest_carga'})
    return sync.build_catalog(capture._encode(payload))


def state(value, marker=True):
    return (value.rows[sync.SOURCE_TABLE][0], sync._marker(value) if marker else None,
            tuple((*row, True) for row in value.rows[sync.DATA_TABLE]))


class SyncCursor(Cursor):
    def __init__(self, value=None, initialized=False):
        super().__init__()
        value = value or catalog()
        self.initial = value.rows[sync.SOURCE_TABLE][0]
        self.marker = sync._marker(value) if initialized else None
        self.rows = [(*row, True) for row in value.rows[sync.DATA_TABLE]]
        self.servers = [(row[1], row[2], row[3], True, True) for row in value.rows[sync.DATA_TABLE]]

    def execute(self, sql, params=None):
        if sql == 'LOCK TABLE operacional.' + sync.SOURCE_TABLE + ' IN SHARE MODE':
            raise PermissionError('Collector cannot take SHARE on the initial source')
        if sql.startswith('SELECT ') and ' FROM operacional.' + sync.SOURCE_TABLE + ' WHERE' in sql:
            self.answer = [self.initial] if self.initial else []
        elif sql.startswith('SELECT ') and ' FROM operacional.' + sync.MARKER_TABLE + ' WHERE' in sql:
            self.answer = [self.marker] if self.marker else []
        elif sql.startswith('SELECT ') and ' FROM operacional.' + sync.DATA_TABLE + ' WHERE' in sql:
            self.answer = [(*row[:-1], False) for row in self.rows] if self.corrupt_readback and self.marker else self.rows
        elif sql.startswith('UPDATE operacional.' + sync.DATA_TABLE):
            self.rows = [(*row[:-1], False) for row in self.rows]
        elif sql.startswith('INSERT INTO operacional.' + sync.DATA_TABLE):
            for row in self.rows:
                if row[:3] != params[:3] and row[3] == params[3] and row[-1]:
                    raise AssertionError('Current-IP uniqueness violated')
            self.rows = [row for row in self.rows if row[:3] != params[:3]] + [(*params, True)]
        elif sql.startswith('INSERT INTO operacional.' + sync.MARKER_TABLE):
            self.marker = params[1:]
        else:
            return super().execute(sql, params)
        self.statements.append((sql, params))

    def fetchone(self):
        return self.answer[0] if self.answer else None


class ConnectivitySyncTests(unittest.TestCase):
    def report(self, value, previous=None):
        return sync._report(previous or state(catalog()), value, {'destino_compativel': True})

    def test_initial_handshake_matches_rows_and_preserves_initial_source(self):
        value = catalog()
        cursor = SyncCursor(value)
        conn, _ = connection(cursor)
        report = sync.inspect_catalog(conn, value)
        self.assertFalse(report['inicializacao_exige_captura_inicial'])
        self.assertFalse(report['base_inicial_divergente'])
        self.assertTrue(report['conteudo_atual_confere'])
        self.assertFalse(report['conteudo_ja_sincronizado'])
        self.assertEqual(sync.write_catalog(conn, value), 'sincronizado')
        self.assertEqual(cursor.initial, value.rows[sync.SOURCE_TABLE][0])
        writes = [sql for sql, _ in cursor.statements if sql.startswith(('INSERT ', 'UPDATE '))]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith('INSERT INTO operacional.' + sync.MARKER_TABLE))

    def test_initial_source_lock_respects_select_insert_only_permissions(self):
        cursor = SyncCursor()
        with self.assertRaises(PermissionError):
            cursor.execute('LOCK TABLE operacional.' + sync.SOURCE_TABLE + ' IN SHARE MODE')
        conn, _ = connection(cursor)
        self.assertEqual(sync.write_catalog(conn, catalog()), 'sincronizado')
        statements = [sql for sql, _ in cursor.statements]
        self.assertIn('LOCK TABLE operacional.' + sync.SOURCE_TABLE + ' IN ACCESS SHARE MODE', statements)
        for table in ('regionais', 'servidores'):
            self.assertIn('LOCK TABLE operacional.' + table + ' IN SHARE MODE', statements)

    def test_first_sync_requires_original_capture_and_exact_database_base(self):
        conn, cursor = connection(SyncCursor())
        newer = catalog(now=NOW + timedelta(minutes=1))
        with self.assertRaises(ImportErrorSafe):
            sync.write_catalog(conn, newer)
        cursor.rows[0] = (*cursor.rows[0][:-1], False)
        with self.assertRaises(ImportErrorSafe):
            sync.write_catalog(conn, catalog())
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) for sql, _ in cursor.statements))

    def test_second_identical_sync_is_noop(self):
        conn, cursor = connection(SyncCursor(initialized=True))
        self.assertEqual(sync.write_catalog(conn, catalog()), 'ja_sincronizado')
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) for sql, _ in cursor.statements))

    def test_new_snapshot_updates_rows_marker_not_initial_or_regional_catalog(self):
        conn, cursor = connection(SyncCursor(initialized=True))
        newer = catalog(now=NOW + timedelta(minutes=1))
        self.assertEqual(sync.write_catalog(conn, newer), 'sincronizado')
        self.assertTrue(sync.inspect_catalog(conn, newer)['conteudo_ja_sincronizado'])
        self.assertEqual(cursor.initial, catalog().rows[sync.SOURCE_TABLE][0])
        for sql, params in cursor.statements:
            self.assertFalse(sql.startswith(('DELETE ', 'ALTER ', 'UPDATE operacional.servidores ', 'UPDATE operacional.regionais ')))
            if sql.startswith(('INSERT ', 'UPDATE ')):
                self.assertNotIn('192.0.2.1', sql)
                self.assertNotIn(sync.SOURCE_TABLE, sql)
                self.assertIsInstance(params, tuple)

    def test_older_capture_and_same_clock_different_digest_block(self):
        older = catalog(now=NOW - timedelta(seconds=1))
        different = frozen()
        different['observacoes'][0]['duracao_ultima_verificacao_segundos'] += 1
        for value in (older, build(different)):
            conn, cursor = connection(SyncCursor(initialized=True))
            with self.assertRaises(ImportErrorSafe):
                sync.write_catalog(conn, value)
            self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) for sql, _ in cursor.statements))

    def test_same_attempt_new_freeze_timestamp_not_a_conflict(self):
        payload = frozen()
        payload['capturado_em'] = (NOW + timedelta(minutes=1)).isoformat()
        value = build(payload)
        report = self.report(value)
        self.assertEqual(report['servidores_com_conflito_na_mesma_tentativa'], 0)
        self.assertFalse(any(report[key] for key in sync.BLOCKED))
        conn, _ = connection(SyncCursor(initialized=True))
        self.assertEqual(sync.write_catalog(conn, value), 'sincronizado')

    def test_new_capture_with_older_attempt_blocks(self):
        payload = frozen()
        payload['capturado_em'] = (NOW + timedelta(minutes=1)).isoformat()
        payload['observacoes'][0]['tentativa_em'] = (NOW - timedelta(seconds=20)).isoformat()
        payload['observacoes'][0]['ultima_confirmacao_em'] = payload['observacoes'][0]['tentativa_em']
        report = self.report(build(payload))
        self.assertEqual(report['servidores_com_tentativa_mais_antiga'], 1)

    def test_same_attempt_changed_content_blocks_even_if_capture_is_newer(self):
        payload = frozen()
        payload['capturado_em'] = (NOW + timedelta(minutes=1)).isoformat()
        payload['observacoes'][0]['status_ultimo_confirmado'] = 'online'
        self.assertEqual(self.report(build(payload))['servidores_com_conflito_na_mesma_tentativa'], 1)

    def test_inconclusive_preserves_previous_confirmation_not_fake_offline(self):
        payload = frozen(now=NOW + timedelta(minutes=1), confirmed=False)
        payload['observacoes'][0]['ultima_confirmacao_em'] = frozen()['observacoes'][0]['ultima_confirmacao_em']
        value = build(payload)
        conn, cursor = connection(SyncCursor(initialized=True))
        self.assertEqual(sync.write_catalog(conn, value), 'sincronizado')
        self.assertFalse(cursor.rows[0][6])
        self.assertEqual(cursor.rows[0][8], catalog().rows[sync.DATA_TABLE][0][8])
        self.assertEqual(capture.summary(value.payload)['por_resultado_da_tentativa'], {'inconclusivo': 1})

    def test_previous_confirmation_cannot_be_erased_regressed_or_changed_at_same_time(self):
        for change in (dict(status_ultimo_confirmado=None, ultima_confirmacao_em=None, duracao_ultima_verificacao_segundos=None),
                       dict(ultima_confirmacao_em=(NOW - timedelta(days=2)).isoformat()),
                       dict(status_ultimo_confirmado='online')):
            payload = frozen(now=NOW + timedelta(minutes=1), confirmed=False)
            payload['observacoes'][0]['ultima_confirmacao_em'] = frozen()['observacoes'][0]['ultima_confirmacao_em']
            payload['observacoes'][0].update(change)
            conn, cursor = connection(SyncCursor(initialized=True))
            with self.subTest(change=change), self.assertRaises(ImportErrorSafe):
                sync.write_catalog(conn, build(payload))
            self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) for sql, _ in cursor.statements))

    def test_absent_rows_retained_and_current_ip_can_be_reassigned(self):
        old_payload = frozen()
        second = {**old_payload['observacoes'][0], 'id_origem': 'id-2', 'ip': '192.0.2.2'}
        old_payload['observacoes'].append(second)
        old = build(old_payload)
        payload = frozen(now=NOW + timedelta(minutes=1))
        payload['observacoes'][0]['ip'] = '192.0.2.2'
        value = build(payload)
        cursor = SyncCursor(old, initialized=True)
        cursor.servers = [('REG_TEST', 'id-1', '192.0.2.2', True, True), ('REG_TEST', 'id-2', '192.0.2.2', False, True)]
        conn, _ = connection(cursor)
        self.assertEqual(sync.write_catalog(conn, value), 'sincronizado')
        report = sync.inspect_catalog(conn, value)
        self.assertEqual(report['banco_registros_preservados'], 2)
        self.assertEqual(report['banco_registros_presentes'], 1)
        self.assertTrue(report['conteudo_ja_sincronizado'])

    def test_changed_ip_without_confirmation_blocks(self):
        payload = frozen(now=NOW + timedelta(minutes=1), confirmed=False)
        payload['observacoes'][0].update(ip='192.0.2.2', ultima_confirmacao_em=frozen()['observacoes'][0]['ultima_confirmacao_em'])
        self.assertEqual(self.report(build(payload))['servidores_com_ip_alterado_sem_confirmacao'], 1)

    def test_future_and_unavailable_lock_block_before_data_mutations(self):
        for locked, value in ((True, catalog(now=datetime.now(timezone.utc) + timedelta(days=2))), (False, catalog())):
            cursor = SyncCursor(initialized=True)
            cursor.locked = locked
            conn, _ = connection(cursor)
            with self.assertRaises(ImportErrorSafe):
                sync.write_catalog(conn, value)
            self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) for sql, _ in cursor.statements))

    def test_sql_missing_source_or_rows_blocks(self):
        for missing in ('initial', 'rows'):
            cursor = SyncCursor()
            setattr(cursor, missing, None if missing == 'initial' else [])
            conn, _ = connection(cursor)
            with self.assertRaises(ImportErrorSafe):
                sync.inspect_catalog(conn, catalog())

    def test_final_readback_mismatch_raises_for_rollback(self):
        cursor = SyncCursor(initialized=True)
        cursor.corrupt_readback = True
        conn, _ = connection(cursor)
        with self.assertRaises(ImportErrorSafe):
            sync.write_catalog(conn, catalog(now=NOW + timedelta(minutes=1)))
        conn.commit.assert_not_called()

    def test_cli_no_apply_readonly_and_no_values_exported(self):
        conn, _ = connection(SyncCursor())
        with patch.object(Path, 'read_bytes', return_value=capture._encode(frozen())), \
             patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch('services.operational_postgres.connect_collector') as connect, redirect_stdout(StringIO()) as output:
            connect.return_value.__enter__.return_value = conn
            self.assertEqual(sync.main(['--source', 'unused']), 0)
            connect.assert_called_once_with(read_only=True)
        result = json.loads(output.getvalue())
        self.assertEqual(result['modo'], 'conferencia_sem_gravacao')
        self.assertFalse(result['sincronizacao_automatica_conectividade'])
        for value in ('192.0.2.1', 'REG_TEST', 'id-1'):
            self.assertNotIn(value, output.getvalue())

    def test_cli_machine_digest_changed_source_and_current_apply_block_connection(self):
        raw = capture._encode(frozen())
        for args, computer in ((['--source', 'unused'], 'OTHER'),
                               (['--source', 'unused', '--apply', '--expected-digest', 'bad'], 'RIGEL'),
                               (['--current', '--apply'], 'RIGEL')):
            with patch.object(Path, 'read_bytes', return_value=raw), patch.dict(os.environ, {'COMPUTERNAME': computer}), \
                 patch('services.operational_postgres.connect_collector') as connect, redirect_stderr(StringIO()):
                self.assertEqual(sync.main(args), 1)
                connect.assert_not_called()
        with patch.object(Path, 'read_bytes', side_effect=[raw, b'changed']), patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch('services.operational_postgres.connect_collector') as connect, redirect_stderr(StringIO()):
            self.assertEqual(sync.main(['--source', 'unused']), 1)
            connect.assert_not_called()

    def test_cli_current_reads_cache_without_writing_and_checks_sql_readonly(self):
        conn, cursor = connection(SyncCursor(initialized=True))
        with patch.object(sync, 'capture_current', return_value=frozen()), \
             patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch('services.operational_postgres.connect_collector') as connect, redirect_stdout(StringIO()) as output:
            connect.return_value.__enter__.return_value = conn
            self.assertEqual(sync.main(['--current']), 0)
            connect.assert_called_once_with(read_only=True)
        self.assertEqual(json.loads(output.getvalue())['modo'], 'conferencia_sem_gravacao')
        self.assertTrue(all(sql.startswith(('SET ', 'SELECT ')) for sql, _ in cursor.statements))

    def test_cli_apply_success_only_after_transaction_finishes(self):
        conn, cursor = connection(SyncCursor())
        with patch.object(Path, 'read_bytes', return_value=capture._encode(frozen())), \
             patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch('services.operational_postgres.connect_collector') as connect, redirect_stdout(StringIO()) as output:
            connect.return_value = conn
            conn.__enter__.return_value = conn
            self.assertEqual(sync.main(['--source', 'unused', '--apply', '--expected-digest', frozen()['digest_carga']]), 0)
            connect.assert_called_once_with(read_only=False)
            conn.__exit__.assert_called_once()
        self.assertEqual(json.loads(output.getvalue())['modo'], 'sincronizado')
        self.assertEqual(cursor.marker, sync._marker(catalog()))

    def test_cli_commit_failure_never_announces_success_or_raw_error(self):
        with patch.object(Path, 'read_bytes', return_value=capture._encode(frozen())), \
             patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch('services.operational_postgres.connect_collector') as connect, \
             patch.object(sync, 'write_catalog', return_value='sincronizado'), \
             redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as error:
            connect.return_value.__exit__.side_effect = RuntimeError('PRIVATE-COMMIT-ERROR')
            self.assertEqual(sync.main(['--source', 'unused', '--apply', '--expected-digest', frozen()['digest_carga']]), 1)
        self.assertEqual(output.getvalue(), '')
        self.assertNotIn('PRIVATE', error.getvalue())


if __name__ == '__main__':
    unittest.main()
