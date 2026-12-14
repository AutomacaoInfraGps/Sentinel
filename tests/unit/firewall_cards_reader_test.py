"""Regional cards validate only authorized firewall evidence and preserve existing summaries."""

from copy import deepcopy
from datetime import datetime
import io
import json
import time
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app

from scripts.database import audit_firewall_reader as audit
from services import firewall_reader as reader
from tests.unit import firewall_reader_test as fixtures
from tests.unit import firewall_regional_reader_test as regional_fixtures
from tests.unit.vpn_manager_only_test import load_function


class FirewallCardsReaderTest(unittest.TestCase):
    setUp = fixtures.FirewallReaderTest.setUp
    prepare = fixtures.FirewallReaderTest.prepare
    enable = fixtures.FirewallReaderTest.enable
    load = fixtures.FirewallReaderTest.load

    def view(self, records=None, *, allowed=None, operational=True):
        records = deepcopy([dict(self.record, regional='REG_PRIVATE')] if records is None else records)
        records += [dict(self.record, nome='DENIED_NAME', serial='DENIED_SERIAL', regional='REG_DENIED')]
        helper = regional_fixtures.FirewallRegionalReaderTest.helper(self, records=records, operational=operational)
        self.info['REG_EMPTY'] = {'nome': 'Empty'}
        before = deepcopy(self.records)
        manager = MagicMock()
        manager.regionais = {'regionais': self.info}
        manager.listar_regionais.return_value = list(self.info)
        permitted = set(['REG_PRIVATE', 'REG_EMPTY'] if allowed is None else allowed)
        grouped = MagicMock(side_effect=helper)
        vpn = MagicMock()
        vpn.project_records.return_value = []
        maintenance, flash = MagicMock(), MagicMock()
        state = self.state
        namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            'gerenciador_regionais': manager, 'gerenciador_switches': MagicMock(),
            '_display_regional_catalog': lambda: self.info,
            '_current_user_groups': lambda: ['synthetic'], 'access_scope': lambda *args: {'allowed': permitted},
            'normalize_regional_code': lambda value: value, 'load_operational_state': lambda: state,
            '_agrupar_firewalls_regionais_cache': grouped,
            '_agrupar_vpns_por_regional': lambda records: {}, 'fortimanager_vpn_reader': vpn,
            '_fresh_operational_records': lambda *args, **kwargs: [],
            '_agrupar_switches_operacionais_atuais': lambda **kwargs: {},
            '_obter_switches_detalhe_regional': lambda *args, **kwargs: (None, []),
            'load_data': lambda group: {}, '_filtrar_antenas_unifi_ocultas': lambda data: data,
            '_agrupar_antenas_unifi_por_regional': lambda *args: {},
            '_obter_regionais_com_firewall_a_vencer': lambda: {'REG_PRIVATE': 1},
            '_obter_links_internet_exibicao': lambda info: [],
            '_mapa_aplicar_manutencoes_regionais': maintenance,
            'render_template': lambda template, **kwargs: kwargs, 'flash': flash,
        }
        function = load_function('listar_regionais', namespace)
        with Flask(__name__).app_context():
            result = function()
        flash.assert_not_called()
        maintenance.assert_called_once()
        manager.listar_regionais.assert_not_called()
        self.assertEqual(self.records, before)
        grouped.assert_called_once_with(
            self.info, operational_state=state, available_regionals=list(self.info),
            audit_surface='regionais', regional_scopes=[code for code in self.info if code in permitted],
        )
        return result

    def test_actual_cards_filter_before_projection_and_keep_summary_inventory_and_license_flags(self):
        self.load()
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = self.view()
        fetch.assert_not_called()
        project.assert_called_once_with([dict(self.record, regional='REG_PRIVATE')], regional='REG_PRIVATE',
                                        operational=True, audit_surface='regionais')
        self.assertEqual([item['codigo'] for item in result['regionais']], ['REG_PRIVATE', 'REG_EMPTY'])
        self.assertEqual([item['total_firewalls'] for item in result['regionais']], [1, 0])
        self.assertEqual(result['regionais'][0]['firewalls'][0], {
            'nome': 'NAME_PRIVATE', 'model': 'MODEL_PRIVATE', 'firmware': '7.4.13',
            'vencimento': None, 'dias_restantes': 0,
            'notificacao_critica': True, 'notificacao_expirada': False, 'sem_sinal': False,
        })
        self.assertEqual(result['regionais'][0]['total_firewalls_a_vencer'], 1)
        self.assertNotIn('DENIED_NAME', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_empty_scope_or_empty_regional_never_consults_reader_memory(self):
        self.load()
        for allowed in ([], ['REG_EMPTY']):
            with patch.object(reader, '_batch_snapshot') as memory:
                result = self.view(allowed=allowed)
            memory.assert_not_called()
            self.assertTrue(all(item['total_firewalls'] == 0 for item in result['regionais']))

    def test_cache_fallback_preserves_ttl_and_does_not_reload_per_regional(self):
        self.load()
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            result = self.view(records=[self.record], operational=False)
        self.cached.assert_called_once_with('firewalls', ttl_seconds=86400)
        self.fresh.assert_called_once_with('firewalls', state=self.state, available_regionals=list(self.info))
        project.assert_called_once_with([self.record], regional='REG_PRIVATE', operational=False, audit_surface='regionais')
        self.assertEqual(result['regionais'][0]['total_firewalls'], 1)

    def test_enabled_and_disabled_pilot_produce_identical_card_summaries(self):
        expected = self.view()
        self.load()
        self.assertEqual(self.view(), expected)
        with patch.object(reader, 'monotonic', return_value=111):
            self.assertEqual(self.view(), expected)
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(self.view(), expected)

    def test_operational_derived_status_is_validated_without_changing_raw_firmware_or_licenses(self):
        self.record['status'] = 'up'
        self.prepare()
        self.load()
        result = self.view(records=[dict(self.record, regional='REG_PRIVATE', status='warning')])
        self.assertEqual(result['regionais'][0]['firewalls'][0]['firmware'], '7.4.13')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 1)

    def test_protected_and_conflicting_binding_or_evidence_stay_local(self):
        self.load()
        for changes in ({'em_manutencao': True, 'status_disponibilidade': 'maintenance'},
                        {'ativo': False}, {'status': 'offline'}, {'firmware': 'OTHER'},
                        {'regional': 'REG_DENIED'}, {'codigo_regional': 'REG_DENIED'},
                        {'ultima_verificacao': '2026-12-08T14:00:00'}, {'serial': 'OTHER'}):
            result = self.view(records=[dict(self.record, **changes)])
            self.assertEqual(result['regionais'][0]['total_firewalls'], 1)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 0)

    def test_unknown_expiry_and_previous_data_keep_the_existing_card_representation(self):
        baseline = deepcopy(self.record['licencas'][0])
        for changes in ({'expiracao': None, 'dias_restantes': 365},
                        {'dados_anteriores': True, 'status': 'indisponivel',
                         'ultima_coleta_valida': '2026-12-01T10:00:00-03:00'}):
            self.record['licencas'][0] = dict(baseline, **changes)
            self.prepare()
            expected = self.view()
            self.load()
            self.assertEqual(self.view(), expected)

    def test_plural_scope_is_explicit_deduplicated_and_rejects_ambiguous_scope(self):
        self.load()
        helper = regional_fixtures.FirewallRegionalReaderTest.helper(self)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            helper(self.info, audit_surface='regionais', regional_scopes=['REG_PRIVATE', 'REG_PRIVATE', 'REG_EMPTY'])
        project.assert_called_once()
        for options in ({'regional_scopes': 'REG_PRIVATE'},
                        {'regional_scopes': ['REG_PRIVATE'], 'regional_scope': 'REG_PRIVATE'},
                        {'regional_scopes': [None, '', ' REG_PRIVATE', 'REG_UNKNOWN']}):
            with patch.object(reader, 'project_records') as project:
                helper(self.info, audit_surface='regionais', **options)
            project.assert_not_called()

    def test_surface_counts_are_separate_and_audit_has_no_sql_or_sensitive_data(self):
        self.load()
        self.view()
        reader.project_records([self.record], regional='REG_PRIVATE')
        reader.project_records([self.record], regional='REG_PRIVATE', audit_surface='detalhe_regional')
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        for surface in ('firewalls', 'detalhe_regional', 'regionais'):
            self.assertEqual(result['leituras_observadas']['por_superficie'][surface]['fontes'],
                             {'postgresql': 1, 'cache_local': 0})
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertNotIn(self.record['ip'], output.getvalue())


if __name__ == '__main__':
    unittest.main()
