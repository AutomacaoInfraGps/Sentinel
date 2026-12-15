"""Regional firewall detail validates only its scoped evidence, without changing sources."""

from copy import deepcopy
from datetime import datetime
import io
import json
import time
import types
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app, request

from scripts.database import audit_firewall_reader as audit
from services import firewall_reader as reader
from tests.unit import firewall_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class FirewallRegionalReaderTest(unittest.TestCase):
    setUp = fixtures.FirewallReaderTest.setUp
    prepare = fixtures.FirewallReaderTest.prepare
    enable = fixtures.FirewallReaderTest.enable
    load = fixtures.FirewallReaderTest.load

    def helper(self, *, records=None, operational=True):
        records = deepcopy(records if records is not None else [dict(self.record, regional='REG_PRIVATE')])
        self.records = records
        self.info = {'REG_PRIVATE': {'nome': 'Synthetic'}, 'REG_DENIED': {'nome': 'Denied'}, 'REG_EMPTY': {}}
        self.state = {'synthetic': True}
        self.fresh = MagicMock(return_value=records if operational else [])
        self.cache_payload = {'firewalls_por_regional': {'REG_PRIVATE': records}}
        self.cached = MagicMock(return_value=self.cache_payload)
        resolver = lambda name, info: {'NAME_PRIVATE': 'REG_PRIVATE', 'DENIED_NAME': 'REG_DENIED'}.get(name)
        return load_function('_agrupar_firewalls_regionais_cache', {
            '_fresh_operational_records': self.fresh, '_carregar_cache_dashboard': self.cached,
            '_resolver_regional_firewall': resolver,
        })

    def detail(self, helper, code='REG_PRIVATE'):
        before = deepcopy(self.records)
        result = helper(self.info, self.state, list(self.info), audit_surface='detalhe_regional', regional_scope=code)
        self.assertEqual(self.records, before)
        return result[code]

    def test_operational_records_have_priority_and_only_selected_regional_is_projected(self):
        self.load()
        records = [dict(self.record, regional='REG_PRIVATE'),
                   dict(self.record, regional='REG_DENIED', nome='DENIED_NAME', serial='DENIED_SERIAL')]
        helper = self.helper(records=records)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = self.detail(helper)
        fetch.assert_not_called()
        self.cached.assert_not_called()
        self.fresh.assert_called_once_with('firewalls', state=self.state, available_regionals=list(self.info))
        project.assert_called_once_with(records[:1], regional='REG_PRIVATE', operational=True, audit_surface='detalhe_regional')
        self.assertEqual(result, records[:1])
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 0})
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_cache_fallback_keeps_original_ttl_without_equipment_queries(self):
        self.load()
        helper = self.helper(records=[self.record], operational=False)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            result = self.detail(helper)
        self.cached.assert_called_once_with('firewalls', ttl_seconds=86400)
        project.assert_called_once_with([self.record], regional='REG_PRIVATE', operational=False, audit_surface='detalhe_regional')
        self.assertEqual(result, [self.record])

    def test_derived_operational_status_is_not_confused_with_raw_fortimanager_status(self):
        self.record['status'] = 'up'
        self.prepare()
        self.load()
        operational = dict(self.record, regional='REG_PRIVATE', status='warning')
        result = self.detail(self.helper(records=[operational]))
        self.assertEqual(result, [operational])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)

    def test_empty_selected_regional_does_not_consult_memory(self):
        self.load()
        helper = self.helper()
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.detail(helper, 'REG_EMPTY'), [])
        snapshot.assert_not_called()

    def test_existing_group_consumers_without_opt_in_never_use_reader(self):
        helper = self.helper()
        with patch.object(reader, 'project_records') as project:
            result = helper(self.info, self.state, list(self.info))
        project.assert_not_called()
        self.assertEqual(result['REG_PRIVATE'], self.records)

    def test_missing_or_malformed_regional_scope_does_not_project_any_regional(self):
        helper = self.helper()
        for scope in (None, '', ' REG_PRIVATE', 'REG_PRIVATE ', 'REG_UNKNOWN'):
            with patch.object(reader, 'project_records') as project:
                helper(self.info, audit_surface='detalhe_regional', regional_scope=scope)
            project.assert_not_called()

    def test_existing_name_grouping_cannot_override_serial_or_embedded_regional_binding(self):
        self.load()
        for changes in ({'serial': 'OTHER'}, {'regional': 'REG_DENIED'}, {'codigo_regional': 'REG_DENIED'},
                        {'ip': '192.0.2.99'}, {'firmware': 'OTHER'}):
            record = dict(self.record, **changes)
            self.assertEqual(self.detail(self.helper(records=[record])), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_protected_unknown_and_different_observations_remain_local(self):
        self.load()
        for changes in ({'em_manutencao': True, 'status_disponibilidade': 'maintenance'}, {'ativo': False},
                        {'status_disponibilidade': 'unknown'}, {'status': 'offline'},
                        {'ultima_verificacao': '2026-12-08T13:58:00'}, {'ultima_verificacao': '2026-12-08T14:00:00'},
                        {'ultima_verificacao': None}):
            record = dict(self.record, **changes)
            self.assertEqual(self.detail(self.helper(records=[record])), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_unknown_expiry_zero_days_and_previous_valid_clock_remain_unmodified(self):
        baseline = deepcopy(self.record['licencas'][0])
        for changes in ({}, {'expiracao': None, 'dias_restantes': 365},
                        {'dados_anteriores': True, 'status': 'indisponivel',
                         'ultima_coleta_valida': '2026-12-01T10:00:00-03:00', 'status_ultima_coleta_valida': 'registered'}):
            self.record['licencas'][0] = dict(baseline, **changes)
            self.prepare()
            self.load()
            result = self.detail(self.helper(records=[self.record], operational=False))
            self.assertEqual(result, [self.record])
            self.assertIsNot(result[0]['licencas'][0], self.record['licencas'][0])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 3)

    def test_disabled_expired_and_failed_projection_preserve_detail(self):
        helper = self.helper()
        self.assertEqual(self.detail(helper), self.records)
        self.load()
        with patch.object(reader, 'monotonic', return_value=111):
            self.assertEqual(self.detail(helper), self.records)
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(self.detail(helper), self.records)

    def test_unknown_audit_surface_is_refused_before_memory_access(self):
        with patch.object(reader, '_batch_snapshot') as memory:
            with self.assertRaises(ValueError):
                reader.project_records([self.record], audit_surface='PRIVATE')
        memory.assert_not_called()

    def test_surface_audit_is_separate_sanitized_read_only_and_rejects_malformed_surfaces(self):
        self.load()
        self.detail(self.helper())
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result['leituras_observadas']['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 0)
        self.assertNotIn('PRIVATE', output.getvalue())
        status = json.loads(self.status.read_text())
        for surfaces in ([], {'PRIVATE': {}}, {'detalhe_regional': {'fontes': {'postgresql': True, 'cache_local': 0}}}):
            status['leituras_observadas']['por_superficie'] = surfaces
            self.status.write_text(json.dumps(status))
            with patch.object(audit, 'datetime', wraps=datetime) as clock, patch('sys.stdout', new_callable=io.StringIO) as output:
                clock.now.return_value = self.now
                self.assertEqual(audit.main([]), 0)
            self.assertFalse(json.loads(output.getvalue())['telemetria_disponivel'])

    def test_actual_detail_route_enforces_access_and_formats_only_requested_regional_after_projection(self):
        self.load()
        helper = self.helper(records=[dict(self.record, regional='REG_PRIVATE'),
                                     dict(self.record, nome='DENIED_NAME', regional='REG_DENIED', serial='DENIED_SERIAL')])
        manager, flash = MagicMock(), MagicMock()
        manager.regionais = {'regionais': self.info}
        namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            'gerenciador_regionais': manager, 'load_operational_state': lambda: self.state,
            '_display_regional_catalog': lambda: self.info,
            '_fresh_operational_records': lambda *args, **kwargs: [],
            '_obter_links_detalhe_regional': lambda *args, **kwargs: [],
            '_obter_vpns_detalhe_regional': lambda *args, **kwargs: [],
            'load_data': lambda name: {}, '_filtrar_antenas_unifi_ocultas': lambda records: records,
            '_agrupar_antenas_unifi_por_regional': lambda *args: {},
            '_agrupar_firewalls_regionais_cache': helper,
            '_agrupar_switches_operacionais_atuais': lambda **kwargs: {},
            '_obter_switches_detalhe_regional': lambda *args, **kwargs: (None, []),
            'flash': flash, 'render_template': lambda template, **context: context,
        }
        function = load_function('detalhar_regional', namespace)
        guard = load_function('enforce_regional_scope', {
            'request': request, 'current_user': types.SimpleNamespace(is_authenticated=True),
            '_current_user_can_access_regional': lambda code: code == 'REG_PRIVATE',
            '_forbidden_response': lambda message: ('denied', 403),
        })
        app = Flask(__name__)
        app.before_request(guard)
        app.add_url_rule('/regional/<codigo_regional>', view_func=function)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            denied = app.test_client().get('/regional/REG_DENIED')
            self.assertEqual(denied.status_code, 403)
            project.assert_not_called()
            result = app.test_client().get('/regional/REG_PRIVATE')
        flash.assert_not_called()
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('DENIED_NAME', result.get_data(as_text=True))
        firewall = result.get_json()['regional']['firewalls'][0]
        self.assertIsNotNone(firewall['ultima_verificacao_formatada'])
        self.assertEqual(firewall['ultima_verificacao'], self.record['ultima_verificacao'])
        project.assert_called_once_with([self.records[0]], regional='REG_PRIVATE', operational=True, audit_surface='detalhe_regional')


if __name__ == '__main__':
    unittest.main()
