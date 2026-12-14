"""Actual regional cards consume only authorized switches through the memory reader."""

from copy import deepcopy
from datetime import datetime
import io
import json
import time
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app

from scripts.database import audit_switch_reader as audit
from services import switch_reader as reader
from tests.unit import switch_reader_test as fixtures
from tests.unit import switch_regional_reader_test as regional_fixtures
from tests.unit.vpn_manager_only_test import load_function


class SwitchCardsReaderTest(unittest.TestCase):
    setUp = fixtures.SwitchReaderTest.setUp
    enable = fixtures.SwitchReaderTest.enable
    load = fixtures.SwitchReaderTest.load

    def view(self, records=None, *, allowed=None, grouped=True):
        records = deepcopy(records if records is not None else [dict(self.record, regional='REG_TLSV_POA')])
        groups = {
            'REG_TLSV_POA': records,
            'REG_DENIED': [dict(self.record, hostid='999', host='PRIVATE_DENIED')],
            'REG_EMPTY': [],
        }
        before = deepcopy(groups)
        info = {
            code: {'nome': code, 'servidores': [], 'descricao': code}
            for code in groups
        }
        manager = MagicMock()
        manager.regionais = {'regionais': info}
        manager.listar_regionais.return_value = list(info)
        helper, switches, _, _ = regional_fixtures.SwitchRegionalReaderTest.helper(self, fallback=records)
        projector = MagicMock(side_effect=helper)
        maintenance = MagicMock()
        flash = MagicMock()
        group = MagicMock(return_value=groups if grouped else None)
        scope = {'allowed': set(allowed if allowed is not None else ['REG_TLSV_POA', 'REG_EMPTY'])}
        state = {'synthetic': True}
        vpn_reader = MagicMock()
        vpn_reader.project_records.return_value = []
        namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            'gerenciador_regionais': manager, 'gerenciador_switches': switches,
            '_display_regional_catalog': lambda: info,
            '_current_user_groups': lambda: ['synthetic'], 'access_scope': lambda *args: scope,
            'normalize_regional_code': lambda value: value,
            'load_operational_state': lambda: state,
            '_agrupar_firewalls_regionais_cache': lambda *args, **kwargs: {},
            '_agrupar_vpns_por_regional': lambda records: {}, 'fortimanager_vpn_reader': vpn_reader,
            '_fresh_operational_records': lambda *args, **kwargs: [],
            '_agrupar_switches_operacionais_atuais': group,
            '_obter_switches_detalhe_regional': projector,
            'load_data': lambda group: {}, '_filtrar_antenas_unifi_ocultas': lambda data: data,
            '_agrupar_antenas_unifi_por_regional': lambda *args: {},
            '_obter_regionais_com_firewall_a_vencer': lambda: {},
            '_obter_links_internet_exibicao': lambda info: [],
            '_mapa_aplicar_manutencoes_regionais': maintenance,
            'render_template': lambda template, **kwargs: kwargs, 'flash': flash,
        }
        function = load_function('listar_regionais', namespace)
        with Flask(__name__).app_context():
            result = function()
        flash.assert_not_called()
        self.assertEqual(groups, before)
        group.assert_called_once_with(
            operational_state=state, regionais_configuradas=info, available_regionals=list(info))
        maintenance.assert_called_once()
        return result, switches, projector

    def test_actual_cards_apply_scope_before_sql_and_preserve_metadata_and_totals(self):
        self.load()
        records = [dict(self.record, regional='REG_TLSV_POA', modelo='manual-model',
                        local='rack', firmware_version='local-version', is_core=True)]
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            result, manager, helper = self.view(records)
        fetch.assert_not_called()
        self.assertEqual([r['codigo'] for r in result['regionais']], ['REG_TLSV_POA', 'REG_EMPTY'])
        self.assertEqual([r['total_switches'] for r in result['regionais']], [1, 0])
        item = result['regionais'][0]['switches'][0]
        for field in records[0]:
            self.assertEqual(item[field], records[0][field])
        self.assertNotIn('PRIVATE_DENIED', repr(result))
        self.assertEqual(helper.call_count, 2)
        project.assert_any_call(records, audit_surface='regionais', regional_scope='REG_TLSV_POA')
        self.assertEqual(manager.mock_calls, [unittest.mock.call.obter_manutencoes_ativas(cache_seconds=60)])
        counts = reader.read_audit_snapshot()['por_superficie']['regionais']
        self.assertEqual(counts['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_denied_and_empty_cards_do_not_load_sql_memory(self):
        self.load()
        for allowed in ([], ['REG_EMPTY']):
            with self.subTest(allowed=allowed), patch.object(reader, '_batch_snapshot') as snapshot:
                result, _, _ = self.view(allowed=allowed)
            snapshot.assert_not_called()
            self.assertTrue(all(r['total_switches'] == 0 for r in result['regionais']))

    def test_disabled_reader_preserves_cards_without_config_or_sql_io(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            result, _, _ = self.view()
        enabled.assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(result['regionais'][0]['total_switches'], 1)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['cache_local'], 1)

    def test_manager_fallback_remains_local_and_does_not_trigger_collection(self):
        self.load()
        result, manager, _ = self.view(grouped=False, allowed=['REG_TLSV_POA'])
        self.assertEqual(result['regionais'][0]['total_switches'], 1)
        self.assertEqual(manager.mock_calls, [unittest.mock.call.obter_switches_regional('TLSV POA'),
                                              unittest.mock.call.obter_manutencoes_ativas(cache_seconds=60)])

    def test_local_newer_maintenance_conflicting_scope_and_unknown_identity_stay_local(self):
        self.load()
        records = [dict(self.record, regional='REG_TLSV_POA', **change) for change in (
            {'ultima_verificacao': self.now.isoformat()},
            {'status': 'maintenance', 'em_manutencao': True, 'status_details': {'reason': 'local'}},
            {'regional_zabbix': 'REG_OTHER'}, {'hostid': '200'},
        )]
        result, _, _ = self.view(records)
        self.assertEqual(result['regionais'][0]['total_switches'], 4)
        for original, projected in zip(records, result['regionais'][0]['switches']):
            self.assertEqual({key: projected[key] for key in original}, original)
        observed = reader.read_audit_snapshot()['por_superficie']['regionais']
        self.assertEqual(observed['fontes'], {'postgresql': 0, 'cache_local': 4})
        self.assertEqual(observed['status_protegido_preservado'], 1)

    def test_newer_sql_evidence_is_formatted_without_changing_card_inventory(self):
        self.load()
        record = dict(self.record, regional='REG_TLSV_POA', status='offline',
                      ultima_verificacao='2026-11-16T10:00:00')
        result, _, _ = self.view([record])
        projected = result['regionais'][0]['switches'][0]
        self.assertEqual(projected['status'], self.record['status'])
        self.assertEqual(projected['ultima_verificacao'], self.record['ultima_verificacao'])
        self.assertNotEqual(projected['ultima_verificacao_formatada'], record['ultima_verificacao'])
        self.assertEqual(result['regionais'][0]['total_switches'], 1)

    def test_duplicate_ip_is_not_used_to_match_unpublished_identity(self):
        self.load()
        result, _, _ = self.view([dict(self.record, regional='REG_TLSV_POA'),
                                  dict(self.record, regional='REG_TLSV_POA', hostid='200')])
        self.assertEqual(result['regionais'][0]['total_switches'], 2)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 1, 'cache_local': 1})

    def test_surface_audit_is_separate_sanitized_and_does_not_query_sql(self):
        self.load()
        self.view()
        reader.project(self.record)
        reader.project_records([self.record], audit_surface='detalhe_regional', regional_scope='REG_TLSV_POA')
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        observed = result['leituras_observadas']
        self.assertEqual(observed['fontes']['postgresql'], 1)
        for surface in ('switches', 'detalhe_regional', 'regionais'):
            self.assertEqual(observed['por_superficie'][surface]['fontes'], {'postgresql': 1, 'cache_local': 0})
        self.assertNotIn(self.record['ip'], output.getvalue())


if __name__ == '__main__':
    unittest.main()
