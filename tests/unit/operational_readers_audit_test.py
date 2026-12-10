"""Consolidated readiness never starts readers or conflates fallback with failure."""

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_readers as audit

NOW = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)


def status():
    return {'modo': 'leitura_preparada', 'consultado_em_utc': NOW.isoformat(), 'diagnostico': None,
            'leituras_observadas': {'desde_inicio_processo_em_utc': (NOW - timedelta(minutes=1)).isoformat(),
                                   'por_superficie': {}}}


class OperationalReadersAuditTest(unittest.TestCase):
    def summarize(self, value=None, active=True):
        return audit.summarize_status(status() if value is None else value, active=active,
                                      surfaces=('mapa', 'regionais'), max_age=10, now=NOW)

    def test_fresh_empty_telemetry_ready_without_forcing_ui_requests(self):
        result = self.summarize()
        self.assertTrue(result['prontidao_confirmada'])
        self.assertEqual(result['superficies_sem_uso_observado'], ['mapa', 'regionais'])

    def test_cache_only_and_protected_status_do_not_imply_failure(self):
        value = status()
        value['leituras_observadas']['por_superficie'] = {
            'mapa': {'fontes': {'postgresql': 0, 'cache_local': 9}, 'PRIVATE': 'SECRET_PRIVATE'}}
        result = self.summarize(value)
        self.assertTrue(result['prontidao_confirmada'])
        self.assertTrue(result['por_superficie']['mapa']['uso_observado'])
        self.assertFalse(result['por_superficie']['mapa']['sql_observado'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_no_double_count_from_legacy_primary_surface_or_identity_leaks(self):
        value = status()
        value['PRIVATE'] = 'SECRET_PRIVATE'
        value['leituras_observadas']['fontes'] = {'postgresql': 1000, 'PRIVATE': 'SECRET_PRIVATE'}
        value['leituras_observadas']['por_superficie'] = {
            'mapa': {'fontes': {'postgresql': 7, 'cache_local': 2, 'cadastro': 1}}}
        result = self.summarize(value)
        self.assertEqual(result['por_superficie']['mapa']['fontes']['postgresql'], 7)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_disabled_stale_future_failed_mode_and_diagnostic_not_ready(self):
        self.assertEqual(self.summarize(active=False)['situacao'], 'desabilitado')
        for field, value in (('consultado_em_utc', (NOW - timedelta(seconds=11)).isoformat()),
                             ('consultado_em_utc', (NOW + timedelta(seconds=1)).isoformat()),
                             ('modo', 'indisponivel'), ('diagnostico', 'SECRET_PRIVATE')):
            data = status()
            data[field] = value
            result = self.summarize(data)
            self.assertFalse(result['prontidao_confirmada'])
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_invalid_counts_unknown_sources_surfaces_and_timestamps_blocked(self):
        for counts in ({'postgresql': True, 'cache_local': 0}, {'postgresql': -1, 'cache_local': 0},
                       {'postgresql': 1.5, 'cache_local': 0}, {'postgresql': 1},
                       {'postgresql': 1, 'cache_local': 0, 'PRIVATE': 7}):
            value = status()
            value['leituras_observadas']['por_superficie'] = {'mapa': {'fontes': counts}}
            with self.assertRaises(ValueError):
                self.summarize(value)
        value = status()
        value['leituras_observadas']['por_superficie'] = {'PRIVATE': {}}
        with self.assertRaises(ValueError):
            self.summarize(value)
        for timestamp in ('invalid', NOW.replace(tzinfo=None).isoformat(), (NOW + timedelta(seconds=1)).isoformat()):
            value = status()
            value['leituras_observadas']['desde_inicio_processo_em_utc'] = timestamp
            with self.assertRaises(ValueError):
                self.summarize(value)

    def test_adapter_only_reads_status_and_flag_never_fetches_refreshes_or_starts(self):
        reader = SimpleNamespace(enabled=MagicMock(return_value=True), READ_SURFACES=('mapa',),
                                 SNAPSHOT_TTL_SECONDS=10, STATUS_PATH=MagicMock(),
                                 fetch_snapshot=MagicMock(), refresh=MagicMock(), start_reader=MagicMock())
        reader.STATUS_PATH.read_text.return_value = json.dumps(status())
        with patch.object(audit, 'import_module', return_value=reader) as imported:
            result = audit.inspect_reader('links', 'link_reader', NOW)
        imported.assert_called_once_with('services.link_reader')
        self.assertTrue(result['prontidao_confirmada'])
        for method in (reader.fetch_snapshot, reader.refresh, reader.start_reader):
            method.assert_not_called()

    def test_missing_or_malformed_domain_does_not_stop_other_domains(self):
        with patch.object(audit, 'READERS', {'one': 'one', 'two': 'two'}), \
                patch.object(audit, 'import_module', side_effect=RuntimeError('SECRET_PRIVATE')):
            result = audit.audit_readers(NOW)
        self.assertEqual(result['leitores_verificados'], 2)
        self.assertEqual(result['leitores_prontos'], 0)
        self.assertEqual(result['dominios_a_verificar'], ['one', 'two'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_worker_publication_during_import_is_measured_after_status_read(self):
        events = []
        data = status()
        data['consultado_em_utc'] = (NOW + timedelta(seconds=0.406)).isoformat()
        reader = SimpleNamespace(enabled=lambda: True, READ_SURFACES=('mapa',),
                                 SNAPSHOT_TTL_SECONDS=10, STATUS_PATH=MagicMock())

        def read_status(**kwargs):
            events.append('read')
            return json.dumps(data)

        def clock(zone):
            events.append('clock')
            return NOW + timedelta(seconds=0.5)

        reader.STATUS_PATH.read_text.side_effect = read_status
        with patch.object(audit, 'import_module', return_value=reader), patch.object(audit, 'datetime') as date:
            date.now.side_effect = clock
            date.fromisoformat.side_effect = datetime.fromisoformat
            result = audit.inspect_reader('links', 'link_reader')
        self.assertEqual(events, ['read', 'clock'])
        self.assertTrue(result['prontidao_confirmada'])
        self.assertEqual(result['idade_publicacao_segundos'], 0.094)

    def test_consolidation_does_not_pass_start_time_as_domain_clock(self):
        with patch.object(audit, 'inspect_reader', return_value={'prontidao_confirmada': True}) as inspect:
            audit.audit_readers()
        self.assertEqual(len(inspect.call_args_list), 17)
        self.assertTrue(all(call.args[2] is None for call in inspect.call_args_list))

    def test_summary_limits_are_explicit_not_a_new_sql_audit(self):
        ready = {'prontidao_confirmada': True}
        with patch.object(audit, 'inspect_reader', return_value=ready):
            result = audit.audit_readers(NOW)
        self.assertEqual(result['leitores_prontos'], 17)
        self.assertTrue(result['todos_leitores_prontos'])
        self.assertFalse(result['postgresql_acessado'])
        self.assertTrue(result['prontidao_nao_comprova_equivalencia_atual_com_sql'])
        self.assertTrue(result['migracao_integral_do_sentinel_nao_afirmada'])

    def test_all_seventeen_real_adapters_accept_empty_fresh_status_without_sql(self):
        for domain, module_name in audit.READERS.items():
            with self.subTest(domain=domain):
                reader = audit.import_module('services.' + module_name)
                with patch.object(reader, 'enabled', return_value=True), \
                        patch.object(Path, 'read_text', return_value=json.dumps(status())), \
                        patch('services.operational_postgres.connect_collector') as connect:
                    self.assertTrue(audit.inspect_reader(domain, module_name, NOW)['prontidao_confirmada'])
                    connect.assert_not_called()

    def test_cli_guard_before_any_reader_import_or_status_access(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'audit_readers') as run, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
                run.assert_not_called()

    def test_cli_returns_attention_code_and_json_without_raw_errors(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}):
            for ready in (True, False):
                with patch.object(audit, 'audit_readers', return_value={'todos_leitores_prontos': ready}), \
                        patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertEqual(audit.main([]), 0 if ready else 1)
                    self.assertEqual(json.loads(output.getvalue())['todos_leitores_prontos'], ready)


if __name__ == '__main__':
    unittest.main()
