"""Optional page pilot: exact identities, permission filtering and isolated telemetry."""

from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts.database import audit_link_reader as audit
from services import link_reader as reader
from tests.unit import link_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class LinkPageReaderTest(unittest.TestCase):
    setUp = fixtures.LinkReaderTest.setUp
    enable = fixtures.LinkReaderTest.enable
    load = fixtures.LinkReaderTest.load

    def page(self, records, allowed=('REG_A',)):
        group = {'DISPLAY REGIONAL': records}
        namespace = {
            '_coletar_links_multiregional': lambda: {
                'success': True, 'links': records, 'links_por_regional': group,
                'sd_wan_por_regional': {'REG_A': {}, 'REG_B': {}},
            },
            '_current_access_scope': Mock(return_value={'allowed': set(allowed)}),
            'normalize_regional_code': lambda code: code,
            'render_template': lambda template, **context: context,
            'flash': Mock(side_effect=AssertionError('page failed')),
        }
        namespace['_projetar_links_pagina'] = load_function('_projetar_links_pagina', namespace)
        return load_function('listar_links', namespace)(), namespace

    def display(self, **changes):
        return dict(self.record, regional='DISPLAY REGIONAL', codigo_regional='REG_A', **changes)

    def test_page_projects_only_allowed_records_once_and_keeps_flat_group_summary_consistent(self):
        self.load()
        local = self.display(status='offline', packet_loss_percent=100,
                             coletado_em='2026-12-08T12:00:00Z', ultima_verificacao='2026-12-08T09:00:00')
        private = dict(local, codigo_regional='REG_B')
        before = deepcopy([local, private])
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, ns = self.page([local, private])
        fetch.assert_not_called()
        project.assert_called_once()
        self.assertEqual(len(project.call_args.args[0]), 1)
        self.assertEqual(result['links'][0]['status'], 'online')
        self.assertEqual(result['links'][0]['regional'], 'DISPLAY REGIONAL')
        self.assertIs(result['links'][0], result['links_por_regional']['DISPLAY REGIONAL'][0])
        self.assertEqual(result['resumo_links']['links_online'], 1)
        self.assertEqual(result['resumo_links']['links_offline'], 0)
        self.assertEqual(result['sd_wan_por_regional'], {'REG_A': {}})
        self.assertEqual([local, private], before)
        ns['_current_access_scope'].assert_called_once()
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_empty_scope_never_invokes_reader(self):
        with patch.object(reader, 'project_records') as project:
            result, _ = self.page([self.display()], allowed=())
        project.assert_not_called()
        self.assertEqual(result['links'], [])
        self.assertEqual(result['links_por_regional'], {})

    def test_display_name_is_not_used_to_guess_missing_code(self):
        self.load()
        local = self.display()
        local.pop('codigo_regional')
        helper = load_function('_projetar_links_pagina', {})
        output, _ = helper([local], {'DISPLAY REGIONAL': [local]})
        self.assertEqual(output, [local])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_three_unconfirmed_links_and_retained_sql_identities_remain_local(self):
        self.load()
        records = [self.display()] + [self.display(
            id=f'UNCONFIRMED_{index}', status='offline', coleta_status_confirmada=False,
            coletado_em=None, modo_verificacao='fortimanager_device_offline') for index in range(3)]
        result, _ = self.page(records)
        self.assertEqual(result['links'], records)
        self.assertEqual(result['resumo_links']['links_offline'], 3)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 1, 'cache_local': 3})

    def test_same_time_conflicts_are_not_counted_as_sql(self):
        self.load()
        for changes in ({'status': 'offline'}, {'packet_loss_percent': 100},
                        {'sla_status': 'inactive'}, {'coleta_status_origem': 'proxy_interface'},
                        {'modo_verificacao': 'interface'}):
            original = dict(self.record, **changes)
            self.assertEqual(reader.project(original, regional='REG_A'), original)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 5})

    def test_exact_observation_preserves_raw_sla_and_metadata_while_counting_sql(self):
        self.load()
        local = self.display(sla_data={'raw': 'PRIVATE'}, provedor='manual', velocidade='1 Gbps')
        result, _ = self.page([local])
        self.assertEqual(result['links'], [local])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 1)

    def test_disabled_expired_failed_reader_preserve_page_without_sql(self):
        local = self.display()
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.page([local])[0]['links'], [local])
        fetch.assert_not_called()
        self.load()
        with patch.object(reader, 'monotonic', return_value=111):
            self.assertEqual(self.page([local])[0]['links'], [local])
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(self.page([local])[0]['links'], [local])

    def test_provenance_and_protected_status_never_promote_to_sql(self):
        self.load()
        for changes in ({'ativo': False}, {'em_manutencao': True}, {'fortigate_host': '192.0.2.99'},
                        {'interface_monitorada': 'OTHER'}, {'id': 'OTHER'}, {'ativo': 'true'}):
            local = self.display(**changes)
            self.assertEqual(self.page([local])[0]['links'], [local])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_worker_is_singleton_daemon_and_hml_never_starts_it(self):
        with patch.object(reader.threading, 'Thread') as thread:
            worker = reader.start_reader()
            self.assertIs(reader.start_reader(), worker)
            thread.assert_called_once()
            self.assertTrue(thread.call_args.kwargs['daemon'])
            worker.start.assert_called_once()
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader.threading, 'Thread') as thread:
            self.assertIsNone(reader.start_reader())
            thread.assert_not_called()

    def test_disabled_worker_never_fetches_or_creates_status(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
        fetch.assert_not_called()
        self.assertFalse(self.status.exists())

    def test_status_write_failure_clears_memory_and_leaves_no_temporary_files(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), \
                patch.object(reader.os, 'replace', side_effect=OSError('PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})
        self.assertIsNone(reader._loaded_at)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_audit_reads_only_sanitized_recent_counts_without_sql_or_writes(self):
        self.load()
        reader.project(self.record, regional='REG_A')
        reader._publish_status('leitura_preparada', 1)
        status = json.loads(self.status.read_text())
        status['consultado_em_utc'] = datetime.now(timezone.utc).isoformat()
        status['SECRET'] = 'PRIVATE'
        status['leituras_observadas']['SECRET'] = 'PRIVATE'
        self.status.write_text(json.dumps(status))
        before = self.status.read_bytes()
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        report = json.loads(output.getvalue())
        self.assertTrue(report['leitor_preparado'])
        self.assertEqual(report['leituras_observadas']['fontes']['postgresql'], 1)
        self.assertFalse(report['postgresql_acessado'])
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertEqual(self.status.read_bytes(), before)

    def test_audit_rejects_stale_future_naive_or_invalid_counts(self):
        self.load()
        original = json.loads(self.status.read_text())
        for changes in ({'consultado_em_utc': '2000-01-01T00:00:00Z'},
                        {'consultado_em_utc': '2999-01-01T00:00:00Z'},
                        {'consultado_em_utc': '2026-12-08T12:00:00'},
                        {'leituras_observadas': {'superficie': 'links', 'fontes': {'postgresql': True, 'cache_local': 0}}}):
            self.status.write_text(json.dumps(dict(original, **changes)))
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main([]), 0)
            self.assertFalse(json.loads(output.getvalue())['telemetria_disponivel'])

    def test_startup_hook_is_optional_and_does_not_import_collectors_in_reader(self):
        root = Path(__file__).resolve().parents[2]
        source = (root / 'run_web_service.py').read_text(encoding='utf-8')
        self.assertIn('from services.link_reader import start_reader as start_link_reader', source)
        self.assertIn('start_link_reader(app.logger)', source)
        source = (root / 'services/link_reader.py').read_text(encoding='utf-8')
        self.assertNotIn('web_config', source)
        self.assertNotIn('fortimanager_api', source)


if __name__ == '__main__':
    unittest.main()
