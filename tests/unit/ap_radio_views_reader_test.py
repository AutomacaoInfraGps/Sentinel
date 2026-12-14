"""Native RF concordance never replaces derived RF or expands regional access."""

import ast
from copy import deepcopy
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import MagicMock, patch

from services import ap_radio_reader as reader
from scripts.database import audit_ap_radio_reader as audit
from tests.unit import ap_radio_reader_test as fixtures
from tests.unit import wlan_views_reader_test as views
from tests.unit.vpn_manager_only_test import load_function


class ApRadioViewsReaderTest(unittest.TestCase):
    setUp = fixtures.ApRadioReaderTest.setUp
    prepare = fixtures.ApRadioReaderTest.prepare
    enable = fixtures.ApRadioReaderTest.enable
    load = fixtures.ApRadioReaderTest.load
    map_namespace = views.WlanViewsReaderTest.map_namespace
    payload = views.WlanViewsReaderTest.payload

    def source(self):
        source = deepcopy(self.native)
        source['aps'][0]['site'] = 'PRIVATE_NAME'
        source['aps'][0]['interferencia'] = {'legado': 37}
        return source

    def resolve(self, regions, label):
        return {'PRIVATE_NAME': 'REG_BAHIA', 'DENIED_LABEL': 'REG_OTHER'}.get(label)

    def validate(self, source, regions=None, surface='antenas'):
        return reader.validate_catalog(source, {'REG_BAHIA': {}} if regions is None else regions,
                                       self.resolve, audit_surface=surface)

    def test_page_detail_and_cards_preserve_all_fields_and_validate_only_authorized_scope(self):
        self.load()
        source = self.source()
        before = deepcopy(source)
        helper = load_function('_projetar_antenas_pagina', {'_mapa_encontrar_regional_unifi': self.resolve})
        for surface, scope in (('antenas', {'regional_scopes': ['REG_BAHIA']}),
                               ('detalhe_regional', {'regional_scope': 'REG_BAHIA'}),
                               ('regionais', {'regional_scopes': ['REG_BAHIA']})):
            with patch('services.ap_reader.project_records', side_effect=lambda records, **kw: deepcopy(records)), \
                    patch('services.wlan_reader.validate_catalog'), patch.object(reader, 'fetch_snapshot') as fetch:
                result = helper(source, {'REG_BAHIA': {}, 'REG_OTHER': {}}, audit_surface=surface, **scope)
            fetch.assert_not_called()
            self.assertEqual(result, before)
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes'],
                             {'postgresql': 1, 'cache_local': 0})
        self.assertEqual(source, before)

    def test_map_neural_and_export_validate_after_real_access_filter_without_mutation_or_sql(self):
        self.load()
        namespace, project, access = self.map_namespace(self.source())
        payload = self.payload(namespace)
        before = deepcopy(payload)
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            with patch('services.wlan_reader.enabled', return_value=False), \
                    patch.object(reader, 'fetch_snapshot') as fetch, \
                    patch.object(reader, 'validate_catalog', wraps=reader.validate_catalog) as validate:
                result = project(payload, audit_surface=surface)
            self.assertEqual(result, access.filter_map_payload(before, [], []))
            self.assertEqual(set(validate.call_args.args[1]), {'REG_BAHIA'})
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
            fetch.assert_not_called()
        self.assertEqual(payload, before)
        namespace['_mapa_recalcular_regionais'].assert_not_called()

    def test_denied_protected_or_disabled_scope_never_validates_or_loads_map_source(self):
        self.load()
        namespace, project, _ = self.map_namespace(self.source())
        for mode in ('denied', 'maintenance', 'inactive', 'disabled'):
            payload = self.payload(namespace)
            if mode == 'denied':
                payload['regionais'] = payload['regionais'][1:]
            elif mode == 'maintenance':
                payload['regionais'][0]['em_manutencao'] = True
            elif mode == 'inactive':
                payload['regionais'][0]['ativo'] = False
            else:
                self.config.write_text('{"enabled":false}')
            with patch('services.wlan_reader.enabled', return_value=False), \
                    patch.object(reader, 'validate_catalog') as validate:
                project(payload)
            validate.assert_not_called()
        namespace['load_data'].assert_not_called()

    def test_unconfirmed_ambiguous_or_misbound_records_are_not_adopted(self):
        self.load()
        for mode in ('unconfirmed', 'duplicate_site', 'duplicate_mac', 'wrong_label', 'wrong_regional'):
            source = self.source()
            if mode == 'unconfirmed':
                source['sites'][0]['coleta_aps_confirmada'] = False
            elif mode == 'duplicate_site':
                source['sites'].append(deepcopy(source['sites'][0]))
            elif mode == 'duplicate_mac':
                source['aps'].append(deepcopy(source['aps'][0]))
            elif mode == 'wrong_label':
                source['aps'][0]['site'] = 'DENIED_LABEL'
            else:
                source['aps'][0]['regional'] = 'REG_OTHER'
            with patch.object(reader, '_lookup') as lookup:
                self.validate(source)
            lookup.assert_not_called()

    def test_many_aps_read_configuration_once_per_batch_and_keep_native_results(self):
        self.load()
        source = self.source()
        original = deepcopy(source)
        expected = next(iter(reader._snapshot['aps'].values()))
        controller_id = reader._snapshot['controller']['id']
        source['aps'] = []
        for index in range(120):
            mac = '02:00:00:00:00:%02x' % index
            record = dict(deepcopy(original['aps'][0]), mac=mac)
            record['radios_nativos']['mac'] = mac
            source['aps'].append(record)
            reader._snapshot['aps'][(controller_id, mac)] = dict(deepcopy(expected), mac=mac)
        before = deepcopy(source)
        with patch.object(reader, '_batch_snapshot', wraps=reader._batch_snapshot) as snapshot, \
                patch.object(reader, 'enabled', wraps=reader.enabled) as enabled, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            self.validate(source)
        snapshot.assert_called_once_with()
        self.assertEqual(enabled.call_count, 2)  # Gate plus one snapshot, not one read per AP.
        fetch.assert_not_called()
        self.assertEqual(source, before)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['antenas']['fontes'],
                         {'postgresql': 120, 'cache_local': 0})
        self.config.write_text('{"enabled":false}')
        self.validate(source)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['antenas']['fontes']['postgresql'], 120)

    def test_clock_and_metric_disagreement_falls_back_without_changing_derived_values(self):
        self.load()
        for mode in ('clock', 'metric', 'protected'):
            source = self.source()
            ap = source['aps'][0]
            if mode == 'clock':
                ap['coletado_em'] = self.now.isoformat()
            elif mode == 'metric':
                ap['radios_nativos']['estatisticas']['registros'][0]['cu_total'] = 19
            else:
                ap['em_manutencao'] = True
            before = deepcopy(source)
            self.validate(source)
            self.assertEqual(source, before)
        counts = reader.read_audit_snapshot()['por_superficie']['antenas']['fontes']
        self.assertEqual(counts, {'postgresql': 0, 'cache_local': 3})

    def test_expired_batch_never_adopts_sql_and_next_call_rechecks_freshness(self):
        self.load()
        source = self.source()
        with patch.object(reader, 'monotonic', return_value=111):
            self.validate(source)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['antenas']['fontes'],
                         {'postgresql': 0, 'cache_local': 1})
        self.validate(source)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['antenas']['fontes'],
                         {'postgresql': 1, 'cache_local': 1})

    def test_optional_validator_failure_preserves_page_and_map(self):
        self.load()
        source = self.source()
        helper = load_function('_projetar_antenas_pagina', {'_mapa_encontrar_regional_unifi': self.resolve})
        namespace, project, access = self.map_namespace(source)
        payload = self.payload(namespace)
        with patch.object(reader, 'validate_catalog', side_effect=RuntimeError('SECRET')), \
                patch('services.ap_reader.project_records', side_effect=lambda records, **kw: deepcopy(records)), \
                patch('services.wlan_reader.enabled', return_value=False):
            self.assertEqual(helper(source, {'REG_BAHIA': {}}), source)
            self.assertEqual(project(payload), access.filter_map_payload(payload, [], []))

    def test_status_is_atomic_aggregate_only_and_audit_rejects_stale_or_sensitive_surfaces(self):
        self.load()
        self.validate(self.source())
        with patch.object(reader, '_now', return_value=datetime.now(timezone.utc)):
            reader._publish_status('leitura_preparada', 'SECRET')
        text = reader.STATUS_PATH.read_text()
        for secret in ('SECRET', 'PRIVATE', '192.0.2.1', '00:11:22:33:44:55'):
            self.assertNotIn(secret, text)
        self.assertFalse(list(reader.STATUS_PATH.parent.glob('*.tmp')))
        self.assertEqual(audit._observed_status()['leituras_observadas']['por_superficie']['antenas']['fontes']['postgresql'], 1)
        status = json.loads(text)
        status['leituras_observadas']['por_superficie']['PRIVATE'] = {}
        reader.STATUS_PATH.write_text(json.dumps(status))
        with self.assertRaises(ValueError):
            audit._observed_status()
        status = json.loads(text)
        status['consultado_em_utc'] = '2000-01-01T00:00:00+00:00'
        reader.STATUS_PATH.write_text(json.dumps(status))
        with self.assertRaises(ValueError):
            audit._observed_status()

    def test_worker_is_singleton_guarded_and_not_started_by_request(self):
        thread = MagicMock()
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread', return_value=thread):
            self.assertIs(reader.start_reader(), thread)
            self.assertIs(reader.start_reader(), thread)
            thread.start.assert_called_once()
        with patch.object(reader, 'allowed_runtime', return_value=False), \
                patch.object(reader.threading, 'Thread') as factory:
            self.assertIsNone(reader.start_reader())
            factory.assert_not_called()
        tree = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.ap_radio_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
