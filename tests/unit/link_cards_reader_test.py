"""Regional cards project authorized canonical links without changing their inventory."""

from copy import deepcopy
from datetime import datetime
import io
import json
import time
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app

from scripts.database import audit_link_reader as audit
from services import link_reader as reader
from services.regional_structure_repository import RegionalStructureError
from tests.unit import link_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class LinkCardsReaderTest(unittest.TestCase):
    setUp = fixtures.LinkReaderTest.setUp
    enable = fixtures.LinkReaderTest.enable
    load = fixtures.LinkReaderTest.load

    def view(self, records=None, *, allowed=None):
        records = deepcopy(records if records is not None else [self.record])
        info = {
            'REG_A': {'nome': 'Regional display', 'links_internet_auto': records},
            'REG_DENIED': {'nome': 'PRIVATE_DENIED', 'links_internet_auto': [dict(self.record, id='DENIED')]},
            'REG_EMPTY': {'links_internet_auto': [], 'links': [dict(self.record, id='LEGACY')]},
        }
        before = deepcopy(info)
        manager = MagicMock()
        manager.regionais = {'regionais': info}
        manager.listar_regionais.return_value = list(info)
        display_catalog = MagicMock(return_value=info)
        scope = {'allowed': set(allowed if allowed is not None else ['REG_A', 'REG_EMPTY'])}
        state = {'synthetic': True}
        fresh = MagicMock(return_value=[])
        canonical = MagicMock(side_effect=lambda regional: regional['links_internet_auto'])
        maintenance = MagicMock()
        flash = MagicMock()
        formatted = MagicMock(side_effect=lambda record: dict(record, formatted=True))
        vpn_reader = MagicMock()
        vpn_reader.project_records.return_value = []
        namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            'gerenciador_regionais': manager, 'gerenciador_switches': MagicMock(),
            '_display_regional_catalog': display_catalog, 'RegionalStructureError': RegionalStructureError,
            '_current_user_groups': lambda: ['synthetic'], 'access_scope': lambda *args: scope,
            'normalize_regional_code': lambda value: value,
            'load_operational_state': lambda: state,
            '_agrupar_firewalls_regionais_cache': lambda *args, **kwargs: {},
            '_agrupar_vpns_por_regional': lambda records: {}, 'fortimanager_vpn_reader': vpn_reader,
            '_fresh_operational_records': fresh,
            '_agrupar_switches_operacionais_atuais': lambda **kwargs: {},
            '_obter_switches_detalhe_regional': lambda *args, **kwargs: (None, []),
            'load_data': lambda group: {}, '_filtrar_antenas_unifi_ocultas': lambda data: data,
            '_agrupar_antenas_unifi_por_regional': lambda *args: {},
            '_obter_regionais_com_firewall_a_vencer': lambda: {},
            '_obter_links_internet_exibicao': canonical,
            '_preparar_link_para_template': formatted,
            '_mapa_aplicar_manutencoes_regionais': maintenance,
            'render_template': lambda template, **kwargs: kwargs, 'flash': flash,
        }
        function = load_function('listar_regionais', namespace)
        with Flask(__name__).app_context():
            result = function()
        flash.assert_not_called()
        self.assertEqual(info, before)
        display_catalog.assert_called_once()
        self.assertTrue(all(call.args[0] == 'vpns' for call in fresh.call_args_list))
        maintenance.assert_called_once()
        return result, formatted, canonical

    def test_actual_cards_scope_precedes_projection_and_totals_metadata_remain_intact(self):
        self.load()
        record = dict(self.record, provedor='manual', velocidade='1 Gbps', interface_local='lan', papel_link='backup')
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, formatted, canonical = self.view([record])
        fetch.assert_not_called()
        project.assert_called_once_with([record], regional='REG_A', audit_surface='regionais')
        self.assertEqual([item['codigo'] for item in result['regionais']], ['REG_A', 'REG_EMPTY'])
        self.assertEqual([item['total_links'] for item in result['regionais']], [1, 0])
        self.assertEqual(result['regionais'][0]['links'], [dict(record, formatted=True)])
        formatted.assert_called_once()
        self.assertEqual(canonical.call_count, 2)
        self.assertNotIn('PRIVATE_DENIED', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_empty_scope_and_empty_canonical_list_do_not_load_reader_or_legacy(self):
        self.load()
        for allowed in ([], ['REG_EMPTY']):
            with patch.object(reader, '_batch_snapshot') as snapshot:
                result, _, _ = self.view(allowed=allowed)
            snapshot.assert_not_called()
            self.assertTrue(all(item['total_links'] == 0 for item in result['regionais']))

    def test_disabled_reader_preserves_cards_and_does_not_read_sql_or_configuration(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            result, _, _ = self.view()
        enabled.assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(result['regionais'][0]['links'], [dict(self.record, formatted=True)])

    def test_expired_snapshot_and_projection_failure_preserve_cards(self):
        self.load()
        with patch.object(reader, 'monotonic', return_value=111):
            result, _, _ = self.view()
        self.assertEqual(result['regionais'][0]['links'], [dict(self.record, formatted=True)])
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            result, _, _ = self.view()
        self.assertEqual(result['regionais'][0]['links'], [dict(self.record, formatted=True)])

    def test_unconfirmed_missing_identity_and_protected_links_are_retained_locally(self):
        self.load()
        records = [dict(self.record, **changes) for changes in (
            {'coleta_status_confirmada': False, 'coletado_em': None, 'status': 'offline'},
            {'id': 'OTHER'}, {'ativo': False}, {'em_manutencao': True},
            {'regional': 'REG_DENIED'}, {'fortigate_host': '192.0.2.99'},
        )]
        result, _, _ = self.view(records)
        self.assertEqual(result['regionais'][0]['links'], [dict(record, formatted=True) for record in records])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 0, 'cache_local': len(records)})

    def test_newer_sql_evidence_precedes_formatting_and_preserves_source_record(self):
        self.load()
        record = dict(self.record, status='offline', packet_loss_percent=100,
                      coletado_em='2026-12-08T12:00:00Z', ultima_verificacao='2026-12-08T09:00:00')
        result, formatted, _ = self.view([record])
        link = result['regionais'][0]['links'][0]
        self.assertEqual(link['status'], 'online')
        self.assertEqual(link['ultima_verificacao'], '2026-12-08T10:00:00')
        self.assertEqual(formatted.call_args.args[0]['status'], 'online')
        self.assertEqual(record['status'], 'offline')

    def test_newer_local_and_same_time_conflict_are_not_counted_as_sql(self):
        self.load()
        records = [dict(self.record, status='offline'),
                   dict(self.record, coletado_em='2026-12-08T13:30:00Z')]
        result, _, _ = self.view(records)
        self.assertEqual(result['regionais'][0]['links'], [dict(record, formatted=True) for record in records])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 0)

    def test_duplicate_ip_does_not_adopt_unknown_identity(self):
        self.load()
        result, _, _ = self.view([self.record, dict(self.record, id='OTHER')])
        self.assertEqual(result['regionais'][0]['total_links'], 2)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 1, 'cache_local': 1})

    def test_raw_sla_is_not_relabelled_with_new_sql_collection_time(self):
        self.load()
        record = dict(self.record, coletado_em='2026-12-08T12:00:00Z', sla_data={'raw': True})
        result, _, _ = self.view([record])
        self.assertEqual(result['regionais'][0]['links'], [dict(record, formatted=True)])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 0)

    def test_audit_keeps_all_three_surfaces_separate_and_does_not_expose_identities(self):
        self.load()
        self.view()
        reader.project(self.record, regional='REG_A')
        reader.project_records([self.record], regional='REG_A', audit_surface='detalhe_regional')
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        for surface in ('links', 'detalhe_regional', 'regionais'):
            self.assertEqual(result['leituras_observadas']['por_superficie'][surface]['fontes'],
                             {'postgresql': 1, 'cache_local': 0})
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertNotIn(self.record['ip'], output.getvalue())


if __name__ == '__main__':
    unittest.main()
