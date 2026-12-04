from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flask import Flask

from scripts.database import audit_server_connectivity_reads as cli
from services import server_connectivity as shared
from services import server_connectivity_read_audit as audit
from services import server_connectivity_reader as reader


class ConnectivityReadAuditTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.server = {'id': 'PRIVATE-ID', 'ip': '192.0.2.10', 'status': 'unknown'}
        self.now = datetime.now(timezone.utc)
        self.local = {
            'tentativa_em': self.now.isoformat(), 'ultima_verificacao': self.now.isoformat(),
            'coletado_em': self.now.isoformat(), 'status': 'online', 'tempo_resposta': 0.1,
            'coleta_status_confirmada': True, 'coleta_status_origem': 'icmp_ping',
            'erro_coleta_codigo': None,
        }
        self.counts = patch.object(audit, '_counts', {})
        self.counts.start()
        self.addCleanup(self.counts.stop)

    def project(self, local, database, server=None, **kwargs):
        with patch.object(shared, 'read_observation', return_value=local), \
                patch.object(reader, 'lookup', return_value=database):
            return shared.project(server or self.server, regional='REG_PRIVATE', **kwargs)

    def test_actual_selected_source_does_not_change_payload_or_export_identity(self):
        with self.app.test_request_context('/mapa?secret=PRIVATE') as context:
            context.request.url_rule = SimpleNamespace(endpoint='api_mapa_dados')
            self.project(self.local, dict(self.local))
        counts = audit.snapshot()
        self.assertEqual(counts['por_superficie']['mapa']['fontes'],
                         {'postgresql': 1, 'cache_local': 0, 'cadastro': 0})
        with patch.object(audit, 'record'):
            before = self.project(self.local, dict(self.local))
        after = self.project(self.local, dict(self.local))
        self.assertEqual(before, after)
        serialized = json.dumps(counts)
        for private in ('PRIVATE', '192.0.2.10', 'secret', 'REG_PRIVATE'):
            self.assertNotIn(private, serialized)

    def test_cache_newer_and_no_observation_are_distinguished(self):
        old = dict(self.local, tentativa_em=(self.now - timedelta(seconds=30)).isoformat())
        with self.app.test_request_context('/') as context:
            context.request.url_rule = SimpleNamespace(endpoint='listar_regionais')
            self.project(self.local, old)
            self.project(None, None)
        sources = audit.snapshot()['por_superficie']['regionais']['fontes']
        self.assertEqual(sources, {'postgresql': 0, 'cache_local': 1, 'cadastro': 1})

    def test_canonical_newer_is_not_counted_as_sql_overlay(self):
        server = dict(self.server, ultima_verificacao=(self.now + timedelta(seconds=1)).isoformat())
        with self.app.test_request_context('/') as context:
            context.request.url_rule = SimpleNamespace(endpoint='api_inventario_servidores')
            self.assertEqual(self.project(None, self.local, server), server)
        self.assertEqual(audit.snapshot()['por_superficie']['servidores']['fontes']['cadastro'], 1)

    def test_protected_status_and_initial_notification_surface_are_explicit(self):
        server = dict(self.server, status='maintenance', em_manutencao=True)
        with self.app.test_request_context('/') as context:
            context.request.url_rule = SimpleNamespace(endpoint='listar_regionais')
            result = self.project(self.local, dict(self.local), server, audit_surface='notificacoes')
        self.assertEqual(result['status'], 'maintenance')
        surfaces = audit.snapshot()['por_superficie']
        self.assertNotIn('regionais', surfaces)
        self.assertEqual(surfaces['notificacoes']['fontes']['postgresql'], 1)
        self.assertEqual(surfaces['notificacoes']['status_protegido_preservado'], 1)

    def test_background_jobs_and_unknown_endpoints_do_not_inflate_counts(self):
        self.project(self.local, dict(self.local))
        with self.app.test_request_context('/') as context:
            context.request.url_rule = SimpleNamespace(endpoint='PRIVATE')
            audit.record('postgresql', surface='mapa')
        self.assertEqual(audit.snapshot()['por_superficie'], {})

    def test_parallel_counts_are_exact_and_snapshots_are_detached(self):
        def record(_):
            with self.app.test_request_context('/') as context:
                context.request.url_rule = SimpleNamespace(endpoint='api_mapa_dados')
                audit.record('postgresql')
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(record, range(100)))
        result = audit.snapshot()
        self.assertEqual(result['por_superficie']['mapa']['fontes']['postgresql'], 100)
        result['por_superficie']['mapa']['fontes']['postgresql'] = 0
        self.assertEqual(audit.snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 100)

    def test_diagnostic_error_is_contained(self):
        with patch.object(audit, 'has_request_context', side_effect=RuntimeError('PRIVATE')):
            audit.record('postgresql')

    def test_reader_publishes_counts_only_in_its_existing_status_cycle(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            with patch.object(reader, 'STATUS_PATH', path), patch.object(reader, 'enabled', return_value=True):
                reader._publish_status('leitura_preparada', 76)
            payload = json.loads(path.read_text())
        self.assertEqual(payload['leituras_observadas'], audit.snapshot())

    def test_cli_only_exports_whitelisted_counts_and_explicit_limits(self):
        status = {
            'consultado_em_utc': self.now.isoformat(), 'modo': 'leitura_preparada',
            'leituras_observadas': {'por_superficie': {
                'mapa': {'fontes': {'postgresql': 76, 'PRIVATE': '192.0.2.10'}, 'secret': 'PRIVATE'},
                'PRIVATE': {'password': 'PRIVATE'},
            }},
        }
        original = deepcopy(status)
        result = cli.build_report(status, self.now, True)
        self.assertTrue(result['publicacao_do_leitor_recente'])
        self.assertFalse(result['auditoria_visual_realizada'])
        self.assertFalse(result['postgresql_consultado_por_este_script'])
        self.assertTrue(result['contagens_sao_projecoes_nao_servidores_unicos'])
        self.assertEqual(result['por_superficie']['mapa']['fontes']['postgresql'], 76)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(status, original)

    def test_old_status_without_telemetry_is_not_evidence_of_actual_reads(self):
        result = cli.build_report({'consultado_em_utc': (self.now - timedelta(seconds=60)).isoformat(),
                                   'modo': 'leitura_preparada'},
                                  self.now, False)
        self.assertFalse(result['publicacao_do_leitor_recente'])
        self.assertFalse(result['telemetria_disponivel'])
        self.assertFalse(result['leitor_preparado'])
        self.assertEqual(result['por_superficie'], {})

    def test_cli_reads_status_without_sql_and_fails_safely_on_invalid_data(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            path.write_text('{}', encoding='utf-8')
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                    patch.object(cli, 'STATUS_PATH', path), patch.object(cli, 'enabled', return_value=True), \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(cli.main([]), 0)
                self.assertFalse(json.loads(output.getvalue())['arquivos_modificados'])
            path.write_text('PRIVATE', encoding='utf-8')
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                    patch.object(cli, 'STATUS_PATH', path), patch('sys.stderr', new_callable=io.StringIO) as error:
                self.assertEqual(cli.main([]), 1)
                self.assertNotIn('PRIVATE', error.getvalue())


if __name__ == '__main__':
    unittest.main()
