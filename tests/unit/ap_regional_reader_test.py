"""Regional AP detail validates only the authorized raw evidence before summary reduction."""

from copy import deepcopy
from datetime import datetime
import io
import json
import time
import types
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app, request

from maintenance_status import apply_zabbix_maintenance
from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from services.unifi_models import normalizar_modelo_ap
from tests.unit import ap_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class ApRegionalReaderTest(unittest.TestCase):
    setUp = fixtures.ApReaderTest.setUp
    prepare = fixtures.ApReaderTest.prepare
    enable = fixtures.ApReaderTest.enable
    load = fixtures.ApReaderTest.load

    def namespace(self, records=None, *, maintenance=False):
        native = deepcopy(self.native)
        native['aps'] = deepcopy([self.record] if records is None else records)
        before = deepcopy(native)
        manager = MagicMock()
        regions = {'REG_BAHIA': {'nome': 'Bahia'}, 'REG_OTHER': {'nome': 'Other'}}
        manager.regionais = {'regionais': regions}
        switches = MagicMock()
        switches.obter_hosts_em_manutencao_direta.return_value = [{'ip': self.record['ip']}] if maintenance else []
        self.source, self.before = native, before
        namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            'gerenciador_regionais': manager, 'gerenciador_switches': switches,
            '_display_regional_catalog': lambda: regions,
            'load_operational_state': lambda: {}, '_fresh_operational_records': lambda *args, **kwargs: [],
            '_obter_links_detalhe_regional': lambda *args, **kwargs: [],
            '_obter_vpns_detalhe_regional': lambda *args, **kwargs: [],
            'load_data': MagicMock(return_value=native), 'normalizar_modelo_ap': normalizar_modelo_ap,
            'apply_zabbix_maintenance': apply_zabbix_maintenance,
            '_agrupar_firewalls_regionais_cache': lambda *args, **kwargs: {},
            '_agrupar_switches_operacionais_atuais': lambda **kwargs: {},
            '_obter_switches_detalhe_regional': lambda *args, **kwargs: (None, []),
            '_mapa_encontrar_regional_unifi': lambda regions, label: {
                'V021_BAHIA': 'REG_BAHIA', 'OTHER_SITE': 'REG_OTHER'}.get(label),
            '_mapa_encontrar_regional_por_nome': lambda *args: None,
            'flash': MagicMock(), 'render_template': lambda template, **context: context,
        }
        for name in ('_deve_ocultar_ap_unifi', '_filtrar_antenas_unifi_ocultas', '_projetar_antenas_pagina',
                     '_mapa_status', '_agrupar_antenas_unifi_por_regional', 'detalhar_regional'):
            load_function(name, namespace)
        return namespace, regions

    def detail(self, records=None, *, maintenance=False, code='REG_BAHIA'):
        namespace, _ = self.namespace(records, maintenance=maintenance)
        guard = load_function('enforce_regional_scope', {
            'request': request, 'current_user': types.SimpleNamespace(is_authenticated=True),
            '_current_user_can_access_regional': lambda code: code == 'REG_BAHIA',
            '_forbidden_response': lambda message: ('denied', 403),
        })
        app = Flask(__name__)
        app.before_request(guard)
        app.add_url_rule('/regional/<codigo_regional>', view_func=namespace['detalhar_regional'])
        result = app.test_client().get('/regional/' + code)
        namespace['flash'].assert_not_called()
        self.assertEqual(self.source, self.before)
        return result, namespace

    def test_actual_route_projects_only_requested_raw_records_after_access_guard(self):
        self.load()
        records = [self.record, dict(self.record, nome='DENIED_NAME', site='OTHER_SITE', site_id='OTHER_SITE'),
                   dict(self.record, nome='HIDDEN_NAME', site='API_TESTE')]
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, namespace = self.detail(records)
        self.assertEqual(result.status_code, 200)
        fetch.assert_not_called()
        namespace['load_data'].assert_called_once_with('unifi')
        project.assert_called_once_with([normalizar_modelo_ap(dict(self.record, em_manutencao=False))],
                                        controller=self.native['controller'], regional='REG_BAHIA',
                                        maintenance_overlay=True, audit_surface='detalhe_regional')
        self.assertNotIn('DENIED_NAME', result.get_data(as_text=True))
        self.assertNotIn('HIDDEN_NAME', result.get_data(as_text=True))
        ap = result.get_json()['regional']['antenas'][0]
        self.assertEqual(ap, {'nome': self.record['nome'], 'ip': self.record['ip'], 'modelo': 'uap',
                             'firmware': '1.2.3', 'status': 'online', 'clientes': 1,
                             'site': 'V021_BAHIA', 'em_manutencao': False})
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_denied_route_does_not_load_source_or_consult_reader(self):
        self.load()
        with patch.object(reader, 'project_records') as project:
            result, namespace = self.detail(code='REG_OTHER')
        self.assertEqual(result.status_code, 403)
        namespace['load_data'].assert_not_called()
        project.assert_not_called()

    def test_empty_hidden_and_other_regional_inventory_never_consult_memory(self):
        self.load()
        for records in ([], [dict(self.record, site='API_TESTE')], [dict(self.record, site='OTHER_SITE')]):
            with patch.object(reader, '_batch_snapshot') as memory:
                result, _ = self.detail(records)
            memory.assert_not_called()
            self.assertEqual(result.get_json()['regional']['antenas'], [])

    def test_existing_maintenance_and_invalid_sql_binding_remain_local(self):
        self.load()
        result, _ = self.detail(maintenance=True)
        ap = result.get_json()['regional']['antenas'][0]
        self.assertTrue(ap['em_manutencao'])
        self.assertEqual(ap['status'], 'maintenance')
        self.snapshot[(self.controller, self.record['mac'])]['codigo_regional'] = 'REG_OTHER'
        self.load()
        result, _ = self.detail()
        self.assertEqual(result.get_json()['regional']['antenas'][0]['status'], 'online')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_older_newer_conflicting_and_unconfirmed_observations_keep_native_summary(self):
        self.load()
        for changes in ({'coletado_em': '2026-11-17T11:59:00Z'}, {'coletado_em': '2026-11-17T12:00:01Z'},
                        {'coleta_status_confirmada': False}, {'firmware': 'other'}, {'mac': '00:11:22:33:44:66'}):
            result, _ = self.detail([dict(self.record, **changes)])
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()['regional']['antenas'][0]['firmware'], changes.get('firmware', '1.2.3'))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_disabled_expired_and_failed_reading_preserve_detail(self):
        expected = self.detail()[0].get_json()
        for mode in ('disabled', 'expired', 'failed'):
            if mode != 'disabled':
                self.load()
            with patch.object(reader, 'monotonic', return_value=111), patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        result, _ = self.detail()
                else:
                    result, _ = self.detail()
            fetch.assert_not_called()
            self.assertEqual(result.get_json(), expected)

    def test_shared_summary_consumers_without_explicit_projection_remain_unchanged(self):
        namespace, regions = self.namespace()
        with patch.object(reader, 'project_records') as project:
            namespace['_agrupar_antenas_unifi_por_regional'](regions, self.native)
        project.assert_not_called()

    def test_explicit_detail_scope_does_not_project_other_regionals_or_unknown_scopes(self):
        self.load()
        namespace, regions = self.namespace([self.record, dict(self.record, site='OTHER_SITE')])
        for scope in ('UNKNOWN', '', True):
            with patch.object(reader, 'project_records') as project:
                namespace['_projetar_antenas_pagina'](self.source, regions, regional_scope=scope,
                                                     audit_surface='detalhe_regional')
            project.assert_not_called()

    def test_audit_separates_surfaces_sanitizes_fields_and_never_queries_sql(self):
        self.load()
        self.detail()
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        observed = result['leituras_observadas']
        self.assertEqual(observed['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        self.assertEqual(observed['por_superficie']['antenas']['fontes']['postgresql'], 0)
        for sensitive in ('PRIVATE', self.record['mac'], self.record['ip']):
            self.assertNotIn(sensitive, output.getvalue())

    def test_malformed_surface_telemetry_is_rejected_without_exporting_unknown_fields(self):
        self.load()
        original = json.loads(reader.STATUS_PATH.read_text())
        for surfaces in ([], {'PRIVATE': {}}, {'detalhe_regional': {'fontes': {'postgresql': True, 'cache_local': 0}}}):
            status = deepcopy(original)
            status['leituras_observadas']['por_superficie'] = surfaces
            reader.STATUS_PATH.write_text(json.dumps(status))
            with patch.object(audit, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = self.now
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    audit._observed_status()


if __name__ == '__main__':
    unittest.main()
