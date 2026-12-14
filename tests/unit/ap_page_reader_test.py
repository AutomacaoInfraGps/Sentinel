"""Actual antennas page validates scoped evidence without SQL requests or cache mutation."""

from copy import deepcopy
from datetime import datetime
import io
import json
import types
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from services.unifi_models import normalizar_modelo_ap
from maintenance_status import apply_zabbix_maintenance
from tests.unit import ap_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class ApPageReaderTest(unittest.TestCase):
    setUp = fixtures.ApReaderTest.setUp
    prepare = fixtures.ApReaderTest.prepare
    enable = fixtures.ApReaderTest.enable
    load = fixtures.ApReaderTest.load

    def page(self, payload=None, *, allowed=None, maintenance=False):
        payload = deepcopy(self.native if payload is None else payload)
        before = deepcopy(payload)
        manager = MagicMock()
        manager.obter_regional.side_effect = lambda code: {'nome': code}
        maintenance_manager = MagicMock()
        maintenance_manager.obter_hosts_em_manutencao_direta.return_value = []
        permitted = {'REG_BAHIA'} if allowed is None else allowed

        def maintain(data, hosts):
            return apply_zabbix_maintenance(data, [{'ip': self.record['ip']}] if maintenance else hosts)

        namespace = {
            'load_data': MagicMock(return_value=payload), 'gerenciador_regionais': manager,
            '_available_regional_codes': lambda: ['REG_BAHIA', 'REG_OTHER'],
            '_display_regional_catalog': lambda: {'REG_BAHIA': {'nome': 'REG_BAHIA'},
                                                 'REG_OTHER': {'nome': 'REG_OTHER'}},
            '_current_access_scope': lambda: {'allowed': permitted}, 'normalize_regional_code': lambda code: code,
            '_mapa_encontrar_regional_unifi': lambda regions, label: {
                'V021_BAHIA': 'REG_BAHIA', 'OTHER_SITE': 'REG_OTHER'}.get(label),
            'normalizar_modelo_ap': normalizar_modelo_ap, 'apply_zabbix_maintenance': maintain,
            'gerenciador_switches': maintenance_manager,
            'current_app': types.SimpleNamespace(logger=MagicMock()),
            'render_template': lambda template, **kwargs: kwargs,
        }
        for name in ('_deve_ocultar_ap_unifi', '_filtrar_antenas_unifi_ocultas',
                     '_filtrar_unifi_por_escopo_regional', '_projetar_antenas_pagina', 'antenas_unifi'):
            load_function(name, namespace)
        result = namespace['antenas_unifi']()
        namespace['load_data'].assert_called_once_with('unifi')
        self.assertEqual(payload, before)
        return result

    def project(self, records=None, **options):
        return reader.project_records([self.record] if records is None else records,
                                      controller=options.get('controller', self.native['controller']),
                                      regional=options.get('regional', 'REG_BAHIA'))

    def test_actual_page_scopes_hidden_denied_and_unbound_devices_before_projection(self):
        self.load()
        native = deepcopy(self.native)
        native['aps'] += [dict(self.record, nome='DENIED', site='OTHER_SITE'),
                          dict(self.record, nome='HIDDEN', site='API_TESTE'),
                          dict(self.record, nome='UNBOUND', site='UNKNOWN')]
        native['sites'] += [{'id': 'DENIED', 'nome': 'OTHER_SITE'}, {'id': 'HIDDEN', 'nome': 'API_TESTE'}]
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = self.page(native)
        fetch.assert_not_called()
        project.assert_called_once_with([normalizar_modelo_ap(dict(self.record, em_manutencao=False))],
                                        controller=native['controller'], regional='REG_BAHIA', maintenance_overlay=True,
                                        audit_surface='antenas')
        self.assertEqual(result['unifi_data']['total_aps'], 1)
        self.assertEqual(result['unifi_data']['clientes_conectados'], 1)
        self.assertEqual([site['nome'] for site in result['sites_agrupados']], ['V021_BAHIA'])
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_denied_empty_and_hidden_only_pages_do_not_access_memory(self):
        self.load()
        for native, allowed in ((self.native, set()), (dict(self.native, aps=[]), {'REG_BAHIA'}),
                                (dict(self.native, aps=[dict(self.record, site='API_TESTE')]), {'REG_BAHIA'})):
            with patch.object(reader, '_batch_snapshot') as snapshot:
                result = self.page(native, allowed=allowed)
            snapshot.assert_not_called()
            self.assertEqual(result['unifi_data']['total_aps'], 0)

    def test_maintenance_is_applied_before_validation_and_not_overwritten(self):
        self.load()
        result = self.page(maintenance=True)
        self.assertEqual(result['unifi_data']['aps'][0]['status'], 'maintenance')
        self.assertTrue(result['unifi_data']['aps'][0]['em_manutencao'])
        self.assertEqual(result['sites_agrupados'][0]['maintenance'], 1)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 1})

    def test_false_overlay_is_normalized_only_when_explicit_and_never_rewrites_ui_or_sql(self):
        self.load()
        record = dict(self.record, em_manutencao=False)
        for overlay, expected in ((False, 0), (True, 1)):
            result = reader.project_records([record], controller=self.native['controller'], regional='REG_BAHIA',
                                            maintenance_overlay=overlay)
            self.assertEqual(result, [record])
            self.assertIsNone(reader._snapshot[(self.controller, self.record['mac'])]['em_manutencao'])
            self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], expected)
        with self.assertRaises(ValueError):
            reader.project_records([record], controller={}, regional='REG_BAHIA', maintenance_overlay='true')

    def test_overlay_does_not_hide_other_divergences_or_native_maintenance(self):
        self.load()
        for changes in ({'clientes': 99}, {'firmware': 'OTHER'}, {'em_manutencao': True},
                        {'coletado_em': '2026-11-17T11:59:00Z'}, {'status': 'offline'}):
            record = {**self.record, 'em_manutencao': False, **changes}
            self.assertEqual(reader.project_records([record], controller=self.native['controller'],
                                                   regional='REG_BAHIA', maintenance_overlay=True), [record])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)
        self.snapshot[(self.controller, self.record['mac'])]['em_manutencao'] = True
        self.load()
        reader.project_records([dict(self.record, em_manutencao=False)], controller=self.native['controller'],
                               regional='REG_BAHIA', maintenance_overlay=True)
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_disabled_expired_failed_and_missing_publication_preserve_native_page(self):
        expected = self.page()
        for mode in ('disabled', 'expired', 'failed'):
            if mode != 'disabled':
                self.load()
            with patch.object(reader, 'monotonic', return_value=111), patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        result = self.page()
                else:
                    result = self.page()
            fetch.assert_not_called()
            self.assertEqual(result, expected)

    def test_exact_snapshot_never_changes_raw_radios_clients_metadata_or_save_clock(self):
        self.load()
        record = dict(self.record, radios_nativos={'version': 1, 'raw': [1]},
                      atualizado_em='old-save-clock', rssi=-42, descricao='manual', credential_ref='SECRET')
        before = deepcopy(record)
        projected = self.project([record])
        self.assertEqual(projected, [before])
        projected[0]['radios_nativos']['raw'].append(2)
        self.assertEqual(record, before)
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 1)

    def test_wrong_endpoint_binding_identity_protected_or_unconfirmed_data_stays_local(self):
        self.load()
        for changes in ({'site_id': None}, {'site': 'OTHER_SITE'}, {'mac': '00:11:22:33:44:66'},
                        {'regional': 'REG_OTHER'}, {'controladora_id': 'OTHER'}, {'ativo': False},
                        {'em_manutencao': True}, {'coleta_status_confirmada': False},
                        {'coletado_em': None}, {'status': 'inativo'}, {'firmware': 'OTHER'},
                        {'clientes': 99}, {'uptime': 999}, {'coletado_em': '2026-11-17T11:59:00Z'},
                        {'coletado_em': '2026-11-17T12:00:01Z'}):
            record = dict(self.record, **changes)
            self.assertEqual(self.project([record]), [record])
        self.project(controller={'ip': '192.0.2.99', 'porta': 8443})
        self.project(regional='REG_OTHER')
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_model_display_name_is_accepted_without_changing_native_sql_model(self):
        self.load()
        record = normalizar_modelo_ap(self.record)
        self.assertNotEqual(record['modelo'], self.record['modelo'])
        self.assertEqual(self.project([record]), [record])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 1)

    def test_batch_access_checks_flag_once_and_preserves_individual_mac_identities(self):
        self.load()
        records = [deepcopy(self.record) for _ in range(10)] + [dict(self.record, mac='00:11:22:33:44:66')]
        with patch.object(reader, 'enabled', return_value=True) as enabled:
            self.assertEqual(self.project(records), records)
        enabled.assert_called_once_with()
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 10, 'cache_local': 1})

    def test_projection_refuses_unknown_surface_before_memory_access(self):
        with patch.object(reader, '_batch_snapshot') as snapshot:
            with self.assertRaises(ValueError):
                reader.project_records([self.record], controller={}, regional='REG_BAHIA', audit_surface='PRIVATE')
        snapshot.assert_not_called()

    def test_worker_is_singleton_daemon_and_does_not_start_on_hml_or_other_hosts(self):
        with patch.object(reader.threading, 'Thread') as thread:
            thread.return_value.is_alive.return_value = True
            self.assertIs(reader.start_reader(), thread.return_value)
            self.assertIs(reader.start_reader(), thread.return_value)
            thread.assert_called_once()
            self.assertTrue(thread.call_args.kwargs['daemon'])
            thread.return_value.start.assert_called_once_with()
        with patch.object(reader, 'allowed_runtime', return_value=False), patch.object(reader.threading, 'Thread') as thread:
            self.assertIsNone(reader.start_reader())
        thread.assert_not_called()

    def test_status_is_atomic_aggregate_only_and_audit_does_not_open_sql(self):
        self.load()
        self.page()
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['leitor_preparado'])
        self.assertEqual(result['leituras_observadas']['fontes'], {'postgresql': 1, 'cache_local': 0})
        for sensitive in ('PRIVATE', self.record['ip'], self.record['mac']):
            self.assertNotIn(sensitive, output.getvalue())
            self.assertNotIn(sensitive, reader.STATUS_PATH.read_text())
        self.assertFalse(list(self.config.parent.glob('.ap-read-*')))

    def test_audit_rejects_stale_future_naive_and_malformed_status(self):
        self.load()
        original = json.loads(reader.STATUS_PATH.read_text())
        for changes in ({'consultado_em_utc': '2000-01-01T00:00:00+00:00'},
                        {'consultado_em_utc': '2099-01-01T00:00:00+00:00'},
                        {'consultado_em_utc': '2026-11-17T12:00:01'},
                        {'leituras_observadas': {'superficie': 'antenas', 'fontes': {'postgresql': True, 'cache_local': 0}}}):
            reader.STATUS_PATH.write_text(json.dumps({**original, **changes}))
            with patch.object(audit, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = self.now
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    audit._observed_status()

    def test_failed_status_publication_preserves_local_fallback_and_removes_temporary_file(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), \
                patch.object(reader.os, 'replace', side_effect=OSError('SECRET')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._loaded_at)
        self.assertFalse(list(self.config.parent.glob('.ap-read-*')))


if __name__ == '__main__':
    unittest.main()
