import ast
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock, patch
import unittest

from scripts.database import audit_admin_reader as audit, audit_readers
from services import admin_reader as reader, admin_observation_storage as storage
from services.admin_observation_repository import AdminObservationError
from tests.unit import admin_observation_consumers_test as fixtures

ROOT, sample = fixtures.ROOT, fixtures.sample


class AdminObservationPrimaryAuditTest(unittest.TestCase):
    def setUp(self):
        fixtures.AdminObservationConsumersTest.setUp(self)
        self.enterContext(patch.object(reader, '_snapshot', None))
        self.enterContext(patch.object(reader, '_loaded_at', None))
        self.enterContext(patch.object(reader, 'STATUS_PATH', self.root / 'status.json'))
        self.now = datetime.now(timezone.utc)
        self.db.stored_at = self.now - timedelta(seconds=1)
        self.enterContext(patch.object(reader, '_now', return_value=self.now))

    def status(self):
        return json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))

    def summarize(self, status):
        return audit_readers.summarize_admin_observation_primary_status(status, now=self.now, max_age=10)

    def test_existing_worker_publishes_only_aggregate_primary_status_without_legacy_fetch(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=AssertionError('No legacy SQL')), \
                patch.object(reader, 'read_current_snapshot', side_effect=AssertionError('No cache')):
            self.assertTrue(reader.refresh())
        status = self.status()
        self.assertEqual(status['modo'], 'persistencia_sql_preparada')
        self.assertEqual(status['contagens_observadas']['dispositivos'], 2)
        self.assertEqual(status['contagens_observadas']['contas_observadas'], 3)
        self.assertEqual(status['revisao'], 1)
        self.assertNotIn('retained', json.dumps(status))
        self.assertTrue(self.summarize(status)['prontidao_confirmada'])

    def test_failed_read_or_invalid_flags_clear_primary_counts_and_never_fallback(self):
        self.assertTrue(reader.refresh())
        self.db.row = None
        self.assertFalse(reader.refresh())
        status = self.status()
        self.assertIsNone(status['contagens_observadas'])
        self.assertIsNone(status['revisao'])
        self.assertFalse(self.summarize(status)['prontidao_confirmada'])
        self.required.write_text('invalid')
        self.assertFalse(reader.refresh())
        self.assertEqual(self.status()['modo'], 'indisponivel')

    def test_stale_future_or_inconsistent_status_never_proves_readiness(self):
        reader.refresh()
        baseline = self.status()
        stale = deepcopy(baseline)
        stale['consultado_em_utc'] = (self.now - timedelta(seconds=11)).isoformat()
        self.assertFalse(self.summarize(stale)['prontidao_confirmada'])
        future = deepcopy(baseline)
        future['consultado_em_utc'] = (self.now + timedelta(seconds=1)).isoformat()
        self.assertFalse(self.summarize(future)['prontidao_confirmada'])
        for field, value in (('revisao', True), ('contagens_observadas', {}),
                             ('relatorio_persistido_em', (self.now + timedelta(seconds=1)).isoformat())):
            status = deepcopy(baseline)
            status[field] = value
            with self.assertRaises(ValueError):
                self.summarize(status)
        status = deepcopy(baseline)
        status['contagens_observadas']['dispositivos'] += 1
        with self.assertRaises(ValueError):
            self.summarize(status)

    def test_default_audit_and_consolidated_read_status_only_not_sql(self):
        reader.refresh()
        with patch.object(storage, 'read', side_effect=AssertionError('No SQL')):
            report = audit.inspect_primary()
            self.assertTrue(report['prontidao_confirmada'])
            self.assertFalse(report['postgresql_acesso_tentado'])
            self.assertTrue(audit_readers.inspect_reader('monitor_admins', 'admin_reader', self.now)['prontidao_confirmada'])
        self.assertEqual(len(audit_readers.READERS), 17)

    def test_explicit_sql_check_works_without_json_or_status_and_failure_is_not_zero(self):
        report = audit.inspect_primary(check_database=True)
        self.assertTrue(report['estado_sql_confirmado'])
        self.assertFalse(report['cadastro_json_lido'])
        self.assertEqual(report['contagens_observadas']['dispositivos'], 2)
        self.db.row = None
        report = audit.inspect_primary(check_database=True)
        self.assertFalse(report['estado_sql_confirmado'])
        self.assertIsNone(report['contagens_observadas'])
        self.assertFalse(report['prontidao_confirmada'])

    def load(self, name, namespace):
        node = next(node for node in ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig')).body
                    if isinstance(node, ast.FunctionDef) and node.name == name)
        node.decorator_list = []
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        return namespace[name]

    def test_map_reprojects_only_in_scope_and_failed_sql_never_uses_cached_admins(self):
        namespace = {'PROJECT_ROOT': self.root,
                     '_mapa_encontrar_regional_por_nome': lambda regions, name: 'ALLOWED' if name == 'FGT' else None}
        project = self.load('_mapa_projetar_admins_primarios', namespace)
        payload = {'regionais': [{'codigo': 'ALLOWED', 'admins': [{'nome': 'STALE'}], 'firewalls': []}]}
        self.assertTrue(project(payload))
        self.assertEqual([item['nome'] for item in payload['regionais'][0]['admins']], ['FGT'])
        self.assertEqual(payload['fontes']['admins'], 'postgresql_exclusivo')
        data = self.repo.read().payload
        data['dispositivos']['FGT'].update(consulta_valida=False, consulta_indisponivel=True)
        self.repo.save(data, expected_revision=1)
        project(payload)
        self.assertEqual(payload['regionais'][0]['admins'][0]['status'], 'desconhecido')
        self.db.row = None
        with self.assertRaises(AdminObservationError):
            project(payload)

    def test_notification_projection_preserves_scoped_bindings_and_does_not_export_accounts(self):
        project = self.load('_notification_project_primary_admins', {})
        data = sample()
        data['dispositivos']['FGT']['novos'] = ['PRIVATE_ACCOUNT']
        rows = [{'nome': 'FGT', 'regional': 'ALLOWED', 'status': 'online'},
                {'nome': 'MISSING', 'regional': 'OTHER', 'status': 'online'}]
        before = deepcopy(rows)
        result = project(rows, data)
        self.assertEqual(result[0]['status'], 'alerta')
        self.assertEqual(result[1]['status'], 'desconhecido')
        self.assertEqual([item['regional'] for item in result], ['ALLOWED', 'OTHER'])
        self.assertEqual(rows, before)
        self.assertNotIn('PRIVATE_ACCOUNT', json.dumps(result))
        data['dispositivos']['FGT'].pop('consulta_valida')
        self.assertEqual(project(rows, data)[0]['status'], 'desconhecido')

    def test_map_resolves_binding_before_scope_so_hidden_regional_cannot_be_reassigned(self):
        def resolve(regions, name):
            return 'DENIED' if 'DENIED' in regions else 'ALLOWED'
        namespace = {'PROJECT_ROOT': self.root, '_mapa_encontrar_regional_por_nome': resolve}
        project = self.load('_mapa_projetar_admins_primarios', namespace)
        allowed = {'codigo': 'ALLOWED', 'admins': [], 'firewalls': []}
        payload = {'regionais': [allowed]}
        project(payload, binding_regionals=[allowed, {'codigo': 'DENIED'}])
        self.assertEqual(allowed['admins'], [])

    def test_notifications_refuse_sql_failure_before_loading_operational_cache(self):
        state = Mock(side_effect=AssertionError('No cached success'))
        route = self.load('_notification_payload', {'PROJECT_ROOT': self.root, 'load_operational_state': state})
        self.db.row = None
        with self.assertRaises(AdminObservationError):
            route()
        state.assert_not_called()

    def test_map_endpoint_does_not_return_stale_cache_after_primary_error(self):
        from tests.unit.vpn_manager_only_test import load_function
        cache = Mock(return_value=({'regionais': []}, 1))
        from flask import request, jsonify
        namespace = {'request': request, 'jsonify': jsonify, '_mapa_carregar_cache': cache,
                     '_mapa_sincronizar_manutencoes_payload': Mock(),
                     '_mapa_cache_esta_fresco': lambda age: True,
                     '_mapa_filtrar_payload_leitura': Mock(side_effect=AdminObservationError())}
        route = load_function('api_mapa_dados', namespace)
        with self.app.test_request_context('/api/mapa/dados'):
            with self.assertRaises(AdminObservationError):
                route()
        cache.assert_called_once()

    def test_operational_state_api_rejects_sql_failure_before_reading_derived_json(self):
        cache = Mock(side_effect=AssertionError('No stale state'))
        route = self.load('api_operational_state', {'PROJECT_ROOT': self.root, 'load_operational_state': cache})
        self.db.row = None
        with self.assertRaises(AdminObservationError):
            route()
        cache.assert_not_called()


if __name__ == '__main__':
    unittest.main()
