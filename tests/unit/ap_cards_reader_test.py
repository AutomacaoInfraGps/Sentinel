"""Regional AP cards validate authorized native evidence before building unchanged summaries."""

from copy import deepcopy
from datetime import datetime
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask

from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from tests.unit import ap_reader_test as fixtures
from tests.unit import ap_regional_reader_test as regional_fixtures
from tests.unit.vpn_manager_only_test import load_function


class ApCardsReaderTest(unittest.TestCase):
    setUp = fixtures.ApReaderTest.setUp
    prepare = fixtures.ApReaderTest.prepare
    enable = fixtures.ApReaderTest.enable
    load = fixtures.ApReaderTest.load

    def cards(self, records=None, *, allowed=None, maintenance=False):
        records = deepcopy([self.record] if records is None else records)
        records += [dict(self.record, nome='DENIED_NAME', site='OTHER_SITE', site_id='OTHER_SITE'),
                    dict(self.record, nome='HIDDEN_NAME', site='API_TESTE')]
        namespace, regions = regional_fixtures.ApRegionalReaderTest.namespace(self, records, maintenance=maintenance)
        regions['REG_EMPTY'] = {'nome': 'Empty'}
        manager = namespace['gerenciador_regionais']
        manager.listar_regionais.return_value = list(regions)
        permitted = {'REG_BAHIA', 'REG_EMPTY'} if allowed is None else allowed
        projection = MagicMock(wraps=namespace['_projetar_antenas_pagina'])
        namespace.update({
            '_current_user_groups': lambda: ['synthetic'], 'access_scope': lambda *args: {'allowed': permitted},
            'normalize_regional_code': lambda code: code,
            '_agrupar_vpns_por_regional': lambda rows: {},
            'fortimanager_vpn_reader': MagicMock(),
            '_obter_regionais_com_firewall_a_vencer': lambda: {},
            '_obter_links_internet_exibicao': lambda info: [],
            '_mapa_aplicar_manutencoes_regionais': MagicMock(),
            '_projetar_antenas_pagina': projection,
        })
        route = load_function('listar_regionais', namespace)
        with Flask(__name__).app_context():
            result = route()
        namespace['flash'].assert_not_called()
        manager.listar_regionais.assert_not_called()
        manager.obter_regional.assert_not_called()
        namespace['load_data'].assert_called_once_with('unifi')
        namespace['_mapa_aplicar_manutencoes_regionais'].assert_called_once()
        self.assertEqual(self.source, self.before)
        projection.assert_called_once()
        self.assertEqual(projection.call_args.kwargs, {
            'audit_surface': 'regionais', 'regional_scopes': [code for code in regions if code in permitted],
        })
        return result, namespace, regions

    def test_cards_project_only_authorized_devices_before_reduction_without_sql_or_mutation(self):
        self.load()
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, _, _ = self.cards()
        fetch.assert_not_called()
        project.assert_called_once()
        self.assertEqual(project.call_args.kwargs, {'controller': self.native['controller'], 'regional': 'REG_BAHIA',
                                                   'maintenance_overlay': True, 'audit_surface': 'regionais'})
        self.assertEqual(project.call_args.args[0][0]['mac'], self.record['mac'])
        self.assertEqual([row['codigo'] for row in result['regionais']], ['REG_BAHIA', 'REG_EMPTY'])
        self.assertEqual([row['total_antenas'] for row in result['regionais']], [1, 0])
        self.assertNotIn('DENIED_NAME', repr(result))
        self.assertNotIn('HIDDEN_NAME', repr(result))
        self.assertEqual(result['regionais'][0]['antenas'], [{
            'nome': self.record['nome'], 'ip': self.record['ip'], 'modelo': 'uap', 'firmware': '1.2.3',
            'status': 'online', 'clientes': 1, 'site': 'V021_BAHIA', 'em_manutencao': False,
        }])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_denied_or_empty_authorized_regionals_do_not_consult_memory(self):
        self.load()
        for allowed in (set(), {'REG_EMPTY'}):
            with patch.object(reader, '_batch_snapshot') as memory:
                result, _, _ = self.cards(allowed=allowed)
            memory.assert_not_called()
            self.assertTrue(all(row['total_antenas'] == 0 for row in result['regionais']))

    def test_individual_maintenance_stays_local_and_card_status_is_preserved(self):
        self.load()
        result, _, _ = self.cards(maintenance=True)
        ap = result['regionais'][0]['antenas'][0]
        self.assertTrue(ap['em_manutencao'])
        self.assertEqual(ap['status'], 'maintenance')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 0, 'cache_local': 1})

    def test_disabled_expired_and_failed_validation_leave_all_cards_unchanged(self):
        expected = self.cards()[0]
        for mode in ('disabled', 'expired', 'failed'):
            self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'monotonic', return_value=111 if mode == 'expired' else 100), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        result = self.cards()[0]
                else:
                    result = self.cards()[0]
            fetch.assert_not_called()
            self.assertEqual(result, expected)

    def test_different_clock_firmware_clients_and_binding_are_not_replaced_by_sql(self):
        self.load()
        for changes in ({'coletado_em': '2026-11-17T11:59:00Z'}, {'coletado_em': '2026-11-17T12:00:01Z'},
                        {'firmware': 'OTHER'}, {'clientes': 37}, {'mac': '00:11:22:33:44:66'},
                        {'codigo_regional': 'REG_OTHER'}, {'coleta_status_confirmada': False}):
            result = self.cards([dict(self.record, **changes)])[0]
            ap = result['regionais'][0]['antenas'][0]
            self.assertEqual(ap['firmware'], changes.get('firmware', self.record['firmware']))
            self.assertEqual(ap['clientes'], changes.get('clientes', self.record['clientes']))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 0)

    def test_plural_scope_is_explicit_deduplicated_and_ambiguous_arguments_are_refused(self):
        self.load()
        namespace, regions = regional_fixtures.ApRegionalReaderTest.namespace(self)
        helper = namespace['_projetar_antenas_pagina']
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            helper(self.native, regions, audit_surface='regionais', regional_scopes=['REG_BAHIA', 'REG_BAHIA', None, ''])
        project.assert_called_once()
        for scopes in ('REG_BAHIA', True, {'REG_BAHIA': True}, []):
            with patch.object(reader, 'project_records') as project:
                helper(self.native, regions, audit_surface='regionais', regional_scopes=scopes)
            project.assert_not_called()
        with patch.object(reader, 'project_records') as project:
            helper(self.native, regions, audit_surface='regionais', regional_scope='REG_BAHIA',
                   regional_scopes=['REG_BAHIA'])
        project.assert_not_called()

    def test_batches_preserve_inventory_order_and_do_not_merge_shared_names_or_addresses(self):
        self.load()
        records = [dict(self.record, nome='Z'), dict(self.record, nome='A', mac='00:11:22:33:44:66')]
        with patch.object(reader, '_batch_snapshot', wraps=reader._batch_snapshot) as memory:
            result = self.cards(records)[0]
        memory.assert_called_once_with()
        self.assertEqual([ap['nome'] for ap in result['regionais'][0]['antenas']], ['A', 'Z'])
        self.assertEqual(result['regionais'][0]['total_antenas'], 2)

    def test_native_radio_extension_never_changes_card_summary_or_source(self):
        self.load()
        expected = self.cards()[0]
        result = self.cards([dict(self.record, radios_nativos={'version': 1, 'raw': [1]},
                                  atualizado_em='original-clock', credential_ref='SECRET')])[0]
        self.assertEqual(result, expected)
        self.assertNotIn('SECRET', repr(result))

    def test_audit_reports_cards_separately_without_sql_or_sensitive_fields(self):
        self.load()
        self.cards()
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        observed = json.loads(output.getvalue())['leituras_observadas']
        self.assertEqual(observed['por_superficie']['regionais']['fontes']['postgresql'], 1)
        self.assertEqual(observed['por_superficie']['antenas']['fontes']['postgresql'], 0)
        self.assertEqual(observed['fontes']['postgresql'], 0)
        for sensitive in ('PRIVATE', self.record['mac'], self.record['ip']):
            self.assertNotIn(sensitive, output.getvalue())


if __name__ == '__main__':
    unittest.main()
