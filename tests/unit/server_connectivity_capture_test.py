"""Offline capture tests using synthetic files and fake SQL cursors only."""
from contextlib import redirect_stdout, redirect_stderr
import copy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import capture_server_connectivity as capture


NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


class FakeCursor:
    def __init__(self, servers=None, regions=None):
        self.servers = servers if servers is not None else [('REG_TEST', 'id-1', '192.0.2.1', True, True)]
        self.regions = regions if regions is not None else [('REG_TEST',)]
        self.statements = []

    def execute(self, sql):
        self.statements.append(sql)

    def fetchall(self):
        return self.regions if 'FROM operacional.regionais' in self.statements[-1] else self.servers

    def fetchone(self):
        return ('sentinel', 'sentinel_collector', 5433)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / 'output' / 'server_connectivity'
        self.directory.mkdir(parents=True)
        self.catalog = {'regionais': {'REG_TEST': {'servidores': [
            dict(id='id-1', ip='192.0.2.1', nome='PRIVATE-NAME', password='PRIVATE-SECRET')]}}}
        self.catalog_path = self.root / 'estrutura_regionais.json'
        self.write_catalog()
        stamp = (NOW - timedelta(seconds=10)).isoformat()
        self.observation = dict(tentativa_em=stamp, status='online', coleta_status_confirmada=True,
                                coleta_status_origem='icmp_ping', ultima_verificacao=stamp,
                                coletado_em=stamp, tempo_resposta=0.1, erro='PRIVATE-ERROR')
        self.path = self.directory / (sha256(b'192.0.2.1').hexdigest() + '.json')
        self.write_observation()

    def write_catalog(self):
        self.catalog_path.write_text(json.dumps(self.catalog), encoding='utf-8')

    def write_observation(self):
        self.path.write_text(json.dumps(self.observation), encoding='utf-8')

    def payload(self):
        return capture.capture_current(self.root, now=NOW)

    def resign(self, payload):
        payload['sha256_projecao'] = capture._hash(payload['observacoes'])
        payload['digest_carga'] = capture._hash({k: v for k, v in payload.items() if k != 'digest_carga'})
        return capture._encode(payload)

    def test_roundtrip_whitelist_and_no_side_effects(self):
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.root.rglob('*.json')}
        with patch('socket.socket', side_effect=AssertionError('network')), \
             patch('subprocess.run', side_effect=AssertionError('subprocess')):
            payload = self.payload()
        raw = capture._encode(payload)
        self.assertEqual(capture.validate_capture(raw), payload)
        for value in (b'PRIVATE-SECRET', b'PRIVATE-NAME', b'PRIVATE-ERROR'):
            self.assertNotIn(value, raw)
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before})
        self.assertFalse(payload['snapshot_atomico'])

    def test_preserved_previous_confirmation_is_not_latest_offline(self):
        old = (NOW - timedelta(days=2)).isoformat()
        self.observation.update(coleta_status_confirmada=False, status='offline', coletado_em=None,
                                ultima_verificacao=old, erro_coleta_codigo='erro_execucao_ping')
        self.write_observation()
        payload = self.payload()
        summary = capture.summary(payload)
        self.assertEqual(summary['por_resultado_da_tentativa'], {'inconclusivo': 1})
        self.assertEqual(payload['observacoes'][0]['ultima_confirmacao_em'], old)
        self.assertEqual(summary['inconclusivos_com_resultado_anterior'], 1)

    def test_first_unconfirmed_attempt_has_no_fabricated_previous_result(self):
        self.observation.pop('status')
        self.observation.pop('ultima_verificacao')
        self.observation.pop('tempo_resposta')
        self.observation.update(coleta_status_confirmada=False, coletado_em=None)
        self.write_observation()
        row = self.payload()['observacoes'][0]
        self.assertIsNone(row['status_ultimo_confirmado'])
        self.assertIsNone(row['ultima_confirmacao_em'])

    def test_duplicate_active_ip_and_identity_rejected(self):
        for server in [dict(id='id-2', ip='192.0.2.1'), dict(id='ID-1', ip='192.0.2.2')]:
            with self.subTest(server=server):
                self.catalog['regionais']['REG_TEST']['servidores'].append(server)
                self.write_catalog()
                with self.assertRaises(capture.CaptureError):
                    self.payload()
                self.catalog['regionais']['REG_TEST']['servidores'].pop()

    def test_inactive_server_does_not_require_observation(self):
        self.catalog['regionais']['REG_TEST']['servidores'].append(dict(id='id-2', ativo=False))
        self.write_catalog()
        self.assertEqual(len(self.payload()['observacoes']), 1)

    def test_missing_old_invalid_or_wrong_origin_blocks_capture(self):
        before = copy.deepcopy(self.observation)
        changes = [dict(tentativa_em=(NOW - timedelta(seconds=301)).isoformat(),
                        coletado_em=(NOW - timedelta(seconds=301)).isoformat(),
                        ultima_verificacao=(NOW - timedelta(seconds=301)).isoformat()),
                   dict(coleta_status_origem='unknown'), dict(coleta_status_confirmada='true'),
                   dict(tempo_resposta=float('nan')), dict(erro_coleta_codigo='PRIVATE-ERROR')]
        for change in changes:
            with self.subTest(change=change):
                self.observation = {**before, **change}
                self.write_observation()
                with self.assertRaises(capture.CaptureError):
                    self.payload()
        self.path.unlink()
        with self.assertRaises(OSError):
            self.payload()

    def test_capture_tampering_and_extra_fields_rejected(self):
        payload = self.payload()
        payload['observacoes'][0]['status_ultimo_confirmado'] = 'offline'
        with self.assertRaises(capture.CaptureError):
            capture.validate_capture(capture._encode(payload))
        payload = self.payload()
        payload['observacoes'][0]['password'] = 'PRIVATE-SECRET'
        with self.assertRaises(capture.CaptureError):
            capture.validate_capture(self.resign(payload))

    def test_resigned_semantic_contradictions_rejected(self):
        for change in [dict(confirmada='true'), dict(status_ultimo_confirmado=None),
                       dict(ultima_confirmacao_em=None), dict(ip='192.0.2.01'),
                       dict(tentativa_em='2026-12-03T11:59:50'),
                       dict(duracao_ultima_verificacao_segundos=-1)]:
            payload = self.payload()
            payload['observacoes'][0].update(change)
            with self.subTest(change=change), self.assertRaises(capture.CaptureError):
                capture.validate_capture(self.resign(payload))

    def test_sql_exact_identity_ip_presence_and_active_coverage(self):
        self.assertTrue(capture.destination_status(FakeCursor(), self.payload())['destino_compativel'])
        cases = [[], [('REG_TEST', 'id-1', '192.0.2.99', True, True)],
                 [('REG_TEST', 'id-1', '192.0.2.1', False, True)],
                 [('REG_TEST', 'id-1', '192.0.2.1', True, False)],
                 [('REG_TEST', 'id-1', '192.0.2.1', True, True), ('REG_TEST', 'id-2', '192.0.2.2', True, True)],
                 [('REG_TEST', 'id-1', '192.0.2.1', True, True), ('REG_TEST', 'id-2', '192.0.2.1', True, True)]]
        for servers in cases:
            with self.subTest(servers=servers):
                self.assertFalse(capture.destination_status(FakeCursor(servers), self.payload())['destino_compativel'])
        self.assertFalse(capture.destination_status(FakeCursor(regions=[]), self.payload())['destino_compativel'])

    def test_sql_inspection_uses_read_only_transaction(self):
        cursor = FakeCursor()
        connection = type('Connection', (), {'cursor': lambda _self: cursor})()
        self.assertTrue(capture.inspect_destination(connection, self.payload())['destino_compativel'])
        self.assertIn('READ ONLY', cursor.statements[0])
        self.assertTrue(all(sql.startswith(('SELECT', 'SET ')) for sql in cursor.statements))

    def test_cli_capture_never_overwrites_and_summary_does_not_export_identities(self):
        target = self.root / 'capture.json'
        with patch.object(capture, 'ROOT', self.root), patch.object(capture, 'capture_current', return_value=self.payload()):
            stdout, stderr = StringIO(), StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(capture.main(['--capture', str(target)]), 0)
                original = target.read_bytes()
                self.assertEqual(capture.main(['--capture', str(target)]), 1)
            self.assertEqual(target.read_bytes(), original)
            for value in ('192.0.2.1', 'REG_TEST', 'id-1', 'PRIVATE-SECRET'):
                self.assertNotIn(value, stdout.getvalue() + stderr.getvalue())

    def test_cli_database_guard_before_secret_access(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'OTHER'}), redirect_stderr(StringIO()):
            self.assertEqual(capture.main(['--source', str(self.root / 'absent.json'), '--check-database']), 1)
        with redirect_stderr(StringIO()):
            self.assertEqual(capture.main(['--check-database']), 1)

    def test_catalog_changed_during_capture_is_rejected(self):
        original = capture._read

        def changing(path):
            result = original(path)
            if path == self.path:
                self.catalog_path.write_text('{}', encoding='utf-8')
            return result

        with patch.object(capture, '_read', side_effect=changing), self.assertRaises(capture.CaptureError):
            self.payload()


if __name__ == '__main__':
    unittest.main()
