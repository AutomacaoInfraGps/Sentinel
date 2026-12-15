"""Regional switch projection uses scoped local rows and never collects equipment."""

from copy import deepcopy
from datetime import datetime
import io
import json
import time
import types
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app, request

from services import switch_reader as reader
from services.regional_structure_repository import RegionalStructureError
from scripts.database import audit_switch_reader as audit
from tests.unit import switch_reader_test as reader_tests
from tests.unit.vpn_manager_only_test import load_function


class SwitchRegionalReaderTest(unittest.TestCase):
    setUp = reader_tests.SwitchReaderTest.setUp
    enable = reader_tests.SwitchReaderTest.enable
    load = reader_tests.SwitchReaderTest.load

    def helper(self, grouped=None, fallback=None):
        manager = MagicMock()
        manager.obter_switches_regional.return_value = fallback or []
        group = MagicMock(return_value=grouped)
        resolve = MagicMock(return_value='TLSV POA')
        namespace = {
            'datetime': datetime, 'switch_reader': reader,
            '_agrupar_switches_operacionais_atuais': group,
            '_resolver_regional_switches': resolve, 'gerenciador_switches': manager,
        }
        load_function('_formatar_ultima_verificacao_switch', namespace)
        helper = load_function('_obter_switches_detalhe_regional', namespace)
        return helper, manager, group, resolve

    def test_scoped_operational_rows_use_one_memory_batch_and_keep_metadata(self):
        self.load()
        record = dict(self.record, modelo='manual', firmware_version='local-firmware',
                      local='rack', is_core=True)
        grouped = {'REG_TLSV_POA': [record], 'REG_DENIED': [dict(record, hostid='999')]}
        before = deepcopy(grouped)
        helper, manager, group, resolve = self.helper()
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            name, rows = helper('REG_TLSV_POA', {}, grouped, True, audit_surface='detalhe_regional')
        project.assert_called_once_with([record], audit_surface='detalhe_regional', regional_scope='REG_TLSV_POA')
        fetch.assert_not_called()
        group.assert_not_called()
        resolve.assert_not_called()
        manager.obter_switches_regional.assert_not_called()
        self.assertEqual(name, 'REG_TLSV_POA')
        for field in ('modelo', 'firmware_version', 'local', 'is_core'):
            self.assertEqual(rows[0][field], record[field])
        self.assertEqual(grouped, before)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 0})
        counts = reader.read_audit_snapshot()['por_superficie']['detalhe_regional']
        self.assertEqual(counts['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_newer_sql_time_is_formatted_after_projection(self):
        self.load()
        record = dict(self.record, status='offline', ultima_verificacao='2026-11-16T10:00:00')
        helper, _, _, _ = self.helper({'REG_TLSV_POA': [record]})
        _, rows = helper('REG_TLSV_POA', {}, audit_surface='detalhe_regional')
        self.assertEqual(rows[0]['ultima_verificacao'], self.record['ultima_verificacao'])
        self.assertNotEqual(rows[0]['ultima_verificacao'], record['ultima_verificacao'])
        self.assertEqual(rows[0]['status'], self.record['status'])
        formatter = load_function('_formatar_ultima_verificacao_switch', {'datetime': datetime})
        self.assertEqual(rows[0]['ultima_verificacao_formatada'], formatter(rows[0]['ultima_verificacao']))

    def test_canonical_regional_code_uses_confirmed_sql_binding_without_mutating_records(self):
        self.load()
        for hint in (None, self.record['regional']):
            record = dict(self.record, regional='REG_TLSV_POA')
            if hint is not None:
                record['regional_zabbix'] = hint
            grouped = {'REG_TLSV_POA': [record]}
            before = deepcopy(grouped)
            helper, _, _, _ = self.helper(grouped)
            _, rows = helper('REG_TLSV_POA', {}, audit_surface='detalhe_regional')
            self.assertEqual(rows[0]['regional'], 'REG_TLSV_POA')
            self.assertEqual(grouped, before)
        counts = reader.read_audit_snapshot()['por_superficie']['detalhe_regional']
        self.assertEqual(counts['fontes'], {'postgresql': 2, 'cache_local': 0})

    def test_canonical_binding_does_not_override_conflicting_origin_or_scope(self):
        self.load()
        for changes, scope in (
            ({'regional': 'REG_TLSV_POA', 'regional_zabbix': 'OTHER'}, 'REG_TLSV_POA'),
            ({'regional': 'REG_OTHER'}, 'REG_TLSV_POA'),
            ({'regional': 'REG_TLSV_POA'}, 'REG_OTHER'),
            ({'regional': 'TLSV POA'}, 'REG_OTHER'),
        ):
            record = dict(self.record, **changes)
            with self.subTest(changes=changes, scope=scope):
                self.assertEqual(reader.project_records(
                    [record], audit_surface='detalhe_regional', regional_scope=scope), [record])
        counts = reader.read_audit_snapshot()['por_superficie']['detalhe_regional']
        self.assertEqual(counts['fontes'], {'postgresql': 0, 'cache_local': 4})

    def test_unbound_sql_record_cannot_acquire_a_binding_from_page_scope(self):
        self.load()
        for code in (None, 'REG_OTHER'):
            for observation in self.snapshot.values():
                observation['codigo_regional'] = code
            record = dict(self.record, regional='REG_TLSV_POA')
            self.assertEqual(reader.project_records(
                [record], audit_surface='detalhe_regional', regional_scope='REG_TLSV_POA'), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_general_page_does_not_infer_canonical_binding_without_explicit_scope(self):
        self.load()
        record = dict(self.record, regional='REG_TLSV_POA')
        self.assertEqual(reader.project(record), record)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 1})

    def test_invalid_scope_is_rejected_before_memory_or_sql_io(self):
        for scope, surface in (('', 'detalhe_regional'), (' REG_TLSV_POA', 'detalhe_regional'),
                               (True, 'detalhe_regional'), ([], 'detalhe_regional'),
                               ('REG_TLSV_POA', 'switches')):
            with self.subTest(scope=scope, surface=surface), \
                    patch.object(reader, '_batch_snapshot') as snapshot:
                with self.assertRaises(ValueError):
                    reader.project_records([self.record], audit_surface=surface, regional_scope=scope)
            snapshot.assert_not_called()

    def test_canonical_binding_does_not_bypass_identity_address_or_evidence_guards(self):
        self.load()
        for changes in ({'hostid': '200'}, {'ip': '192.0.2.99'}, {'status': 'offline'},
                        {'em_manutencao': True}, {'ativo': False},
                        {'ultima_verificacao': self.now.isoformat()}, {'warning_problemas': ['local-alert']}):
            record = dict(self.record, regional='REG_TLSV_POA', **changes)
            with self.subTest(changes=changes):
                self.assertEqual(reader.project_records(
                    [record], audit_surface='detalhe_regional', regional_scope='REG_TLSV_POA'), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_local_newer_conflicting_and_maintenance_evidence_is_preserved(self):
        self.load()
        for record in (
            dict(self.record, ultima_verificacao='2026-12-07T15:30:00'),
            dict(self.record, status='offline'),
            dict(self.record, status='maintenance', em_manutencao=True,
                 status_details={'reason': 'planned'}),
            dict(self.record, hostid='200'),
        ):
            with self.subTest(record=record):
                helper, _, _, _ = self.helper({'REG_TLSV_POA': [record]})
                _, rows = helper('REG_TLSV_POA', {}, audit_surface='detalhe_regional')
                self.assertEqual({key: rows[0][key] for key in record}, record)
        counts = reader.read_audit_snapshot()['por_superficie']['detalhe_regional']
        self.assertEqual(counts['fontes'], {'postgresql': 0, 'cache_local': 4})
        self.assertEqual(counts['status_protegido_preservado'], 1)

    def test_disabled_and_stale_memory_preserve_local_without_querying_sql(self):
        for stale in (False, True):
            if stale:
                self.load()
            helper, _, _, _ = self.helper({'REG_TLSV_POA': [self.record]})
            with patch.object(reader, 'monotonic', return_value=111), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                _, rows = helper('REG_TLSV_POA', {}, audit_surface='detalhe_regional')
            fetch.assert_not_called()
            self.assertEqual({key: rows[0][key] for key in self.record}, self.record)

    def test_missing_regional_in_group_does_not_borrow_or_fall_back(self):
        helper, manager, _, resolve = self.helper({'REG_OTHER': [self.record]})
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(helper('REG_TLSV_POA', {}, audit_surface='detalhe_regional'), ('REG_TLSV_POA', []))
        snapshot.assert_not_called()
        resolve.assert_not_called()
        manager.obter_switches_regional.assert_not_called()

    def test_manager_fallback_keeps_resolved_name_and_does_not_collect(self):
        self.load()
        helper, manager, group, resolve = self.helper(fallback=[self.record])
        with patch.object(reader, 'fetch_snapshot') as fetch:
            name, rows = helper('REG_TLSV_POA', {}, audit_surface='detalhe_regional')
        self.assertEqual(name, 'TLSV POA')
        self.assertEqual(len(rows), 1)
        group.assert_called_once_with()
        resolve.assert_called_once_with('REG_TLSV_POA', {})
        self.assertEqual(manager.mock_calls, [unittest.mock.call.obter_switches_regional('TLSV POA')])
        fetch.assert_not_called()

    def test_preventive_default_path_does_not_enable_sql_projection(self):
        for grouped in (None, {'REG_TLSV_POA': [self.record]}):
            helper, _, _, _ = self.helper(grouped, [self.record])
            with patch.object(reader, 'project_records') as project:
                _, rows = helper('REG_TLSV_POA', {})
            project.assert_not_called()
            self.assertEqual(len(rows), 1)

    def test_surface_counters_and_returned_copies_are_isolated(self):
        self.load()
        reader.project(self.record)
        reader.project_records([dict(self.record, status='maintenance')], audit_surface='detalhe_regional')
        observed = reader.read_audit_snapshot()
        self.assertEqual(observed['fontes'], {'postgresql': 1, 'cache_local': 0})
        self.assertEqual(observed['status_protegido_preservado'], 0)
        observed['por_superficie']['detalhe_regional']['fontes']['cache_local'] = 999
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['cache_local'], 1)

    def test_unknown_surface_is_rejected_before_io(self):
        with patch.object(reader, '_batch_snapshot') as snapshot:
            with self.assertRaises(ValueError):
                reader.project_records([self.record], audit_surface='PRIVATE')
        snapshot.assert_not_called()

    def test_audit_sanitizes_surface_counts_without_sql(self):
        self.load()
        reader.project_records([self.record], audit_surface='detalhe_regional')
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        self.assertEqual(result['superficies_preparadas'], [
            'switches', 'detalhe_regional', 'regionais', 'notificacoes',
            'mapa', 'fluxo_neural', 'exportacao_fluxo_neural',
        ])
        self.assertEqual(result['leituras_observadas']['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        self.assertNotIn(self.record['ip'], output.getvalue())

    def test_audit_rejects_invalid_surfaces_and_protected_counts(self):
        for surfaces in ([], {'PRIVATE': {}}, {'detalhe_regional': []},
                         {'detalhe_regional': {'fontes': {'postgresql': True, 'cache_local': 0},
                                               'status_protegido_preservado': 0}},
                         {'detalhe_regional': {'fontes': {'postgresql': 1, 'cache_local': 0},
                                               'status_protegido_preservado': 1}}):
            with self.subTest(surfaces=surfaces), self.assertRaises((ValueError, KeyError, TypeError)):
                audit._audit_surfaces({'por_superficie': surfaces})

    def test_actual_route_scopes_access_before_projecting_only_requested_regional(self):
        self.load()
        helper, _, _, _ = self.helper()
        canonical = dict(self.record, regional='REG_TLSV_POA')
        groups = {'REG_TLSV_POA': [canonical], 'REG_DENIED': [dict(self.record, hostid='999')]}
        manager = MagicMock()
        manager.regionais = {'regionais': {'REG_TLSV_POA': {'nome': 'Synthetic'}, 'REG_DENIED': {'nome': 'Denied'}}}
        flash = MagicMock()
        namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            '_display_regional_catalog': lambda: manager.regionais['regionais'],
            'RegionalStructureError': RegionalStructureError,
            'gerenciador_regionais': manager, 'load_operational_state': lambda: {},
            '_fresh_operational_records': lambda *args, **kwargs: [],
            '_obter_links_detalhe_regional': lambda *args, **kwargs: [],
            '_obter_vpns_detalhe_regional': lambda *args, **kwargs: [],
            'load_data': lambda name: {}, '_filtrar_antenas_unifi_ocultas': lambda rows: rows,
            '_agrupar_antenas_unifi_por_regional': lambda *args: {},
            '_agrupar_firewalls_regionais_cache': lambda *args, **kwargs: {},
            '_agrupar_switches_operacionais_atuais': lambda **kwargs: groups,
            '_obter_switches_detalhe_regional': helper, 'flash': flash,
            'render_template': lambda template, **kwargs: kwargs,
        }
        view = load_function('detalhar_regional', namespace)
        guard = load_function('enforce_regional_scope', {
            'request': request, 'current_user': types.SimpleNamespace(is_authenticated=True),
            '_current_user_can_access_regional': lambda code: code == 'REG_TLSV_POA',
            '_forbidden_response': lambda message: ('denied', 403),
        })
        app = Flask(__name__)
        app.before_request(guard)
        app.add_url_rule('/regional/<codigo_regional>', view_func=view)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            response = app.test_client().get('/regional/REG_DENIED')
            self.assertEqual(response.status_code, 403)
            project.assert_not_called()
            response = app.test_client().get('/regional/REG_TLSV_POA')
        self.assertEqual(response.status_code, 200)
        project.assert_called_once_with([canonical], audit_surface='detalhe_regional', regional_scope='REG_TLSV_POA')
        self.assertNotIn('999', response.get_data(as_text=True))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        flash.assert_not_called()


if __name__ == '__main__':
    unittest.main()
