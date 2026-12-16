import ast
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import audit_switch_observation_source as source


def sample():
    return {'PRIVATE_HOST': {'hostid': '12345', 'regional': None, 'ip': '192.0.2.10',
        'status': 'warning', 'ultima_verificacao': '2026-12-16T09:00:00',
        'modelo': 'PRIVATE_MODEL', 'modelo_source': 'PRIVATE_SOURCE', 'local': 'PRIVATE_LOCATION',
        'is_core': False, 'core_source': None, 'em_manutencao': False,
        'status_reason': 'PRIVATE_REASON', 'status_details': 'PRIVATE_DETAILS',
        'warning_problemas': ['PRIVATE_ALERT_2', 'PRIVATE_ALERT_1'], 'warning_resumo': 'PRIVATE_SUMMARY',
        'maintenance_status': '0', 'maintenance_type': 0, 'maintenanceid': None,
        'maintenance_scope': None, 'zabbix_host': 'PRIVATE_ZABBIX', 'zabbix_name': 'PRIVATE_NAME'}}


def encode(payload):
    return json.dumps(payload, ensure_ascii=True).encode()


class SwitchObservationSourceTest(unittest.TestCase):
    def test_full_source_simulation_preserves_input_and_only_exports_aggregates(self):
        payload = sample()
        before = deepcopy(payload)
        report = source.simulate(encode(payload))
        self.assertEqual(payload, before)
        self.assertEqual(report['switches'], 1)
        self.assertEqual(report['por_origem'], {'zabbix': 1})
        self.assertEqual(report['horarios_ultima_verificacao'], {'sem_fuso': 1})
        self.assertEqual(report['alertas_declarados'], 2)
        self.assertEqual(report['sem_rotulo_regional_preenchido'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertNotIn('192.0.2.10', json.dumps(report))
        for field in ('postgresql_acessado', 'cofre_acessado', 'coletor_executado',
                      'equipamentos_consultados', 'arquivos_modificados', 'backend_alterado',
                      'firmware_sqlite_acessado', 'metadados_manuais_aplicados', 'vinculos_regionais_validados'):
            self.assertFalse(report[field])

    def test_digest_includes_alert_order_text_and_absence_without_depends_on_json_format(self):
        payload = sample()
        first = source.simulate(encode(payload))['digest_carga']
        self.assertEqual(first, source.simulate(json.dumps(payload, sort_keys=True, indent=2).encode())['digest_carga'])
        for field, value in (('warning_problemas', ['PRIVATE_ALERT_1', 'PRIVATE_ALERT_2']),
                             ('is_core', None), ('status_details', 'DIFFERENT')):
            changed = deepcopy(payload)
            changed['PRIVATE_HOST'][field] = value
            self.assertNotEqual(first, source.simulate(encode(changed))['digest_carga'])
        del payload['PRIVATE_HOST']['is_core']
        self.assertNotEqual(first, source.simulate(encode(payload))['digest_carga'])

    def test_local_identity_is_separate_from_zabbix_and_duplicates_are_never_fused(self):
        payload = sample()
        payload['LOCAL_ONLY'] = {'local_only': True, 'status': 'unknown', 'hostid': None}
        self.assertEqual(source.simulate(encode(payload))['por_origem'], {'zabbix': 1, 'local': 1})
        payload['SECOND'] = deepcopy(payload['PRIVATE_HOST'])
        with self.assertRaises(ValueError):
            source.simulate(encode(payload))
        del payload['SECOND']
        payload['local_only'] = dict(payload['LOCAL_ONLY'])
        with self.assertRaises(ValueError):
            source.simulate(encode(payload))

    def test_invalid_flags_types_dates_and_identities_are_rejected(self):
        for field, value in (('hostid', True), ('hostid', None), ('hostid', '001'),
                             ('is_core', 1), ('local_only', 'yes'), ('em_manutencao', 0),
                             ('ultima_verificacao', 'PRIVATE_INVALID_DATE'),
                             ('ultima_verificacao', '2026-12-16'),
                             ('status_details', {'password': 'PRIVATE_SECRET'}),
                             ('warning_problemas', ['PRIVATE', 2]), ('warning_problemas', {}),
                             ('maintenance_status', True), ('maintenanceid', -1),
                             ('modelo', '\ud800'), ('local', 'A\x00B')):
            payload = sample()
            payload['PRIVATE_HOST'][field] = value
            with self.subTest(field=field), self.assertRaises((ValueError, UnicodeError)):
                source.simulate(encode(payload))

    def test_unknown_fields_block_digest_without_printing_names_or_values(self):
        payload = sample()
        payload['PRIVATE_HOST']['PRIVATE_SECRET_FIELD'] = 'PRIVATE_SECRET'
        output = io.StringIO()
        with patch.object(source, '_read', return_value=encode(payload)), redirect_stdout(output):
            self.assertEqual(source.main([]), 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report['campos_desconhecidos'], 1)
        self.assertNotIn('digest_carga', report)
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_bad_json_duplicates_nonfinite_oversize_and_empty_are_not_confirmed_inventory(self):
        for raw in (b'', b'[]', b'{"host":{},"host":{}}', b'{"host":{"hostid":NaN}}',
                    b'\xff', b' ' * (source.MAX_BYTES + 1)):
            with self.assertRaises((ValueError, UnicodeError)):
                source.load(raw)
        with self.assertRaises(ValueError):
            source.simulate(b'{}')
        self.assertEqual(source.simulate(b'{}', allow_empty=True)['switches'], 0)

    def test_selected_source_is_read_twice_and_changed_or_missing_source_never_gets_digest(self):
        raw = encode(sample())
        for effect, expected in (([raw, raw], 0), ([raw, b'{}'], 1), ([OSError('PRIVATE_PATH')], 1)):
            output = io.StringIO()
            with patch.object(source, '_read', side_effect=effect), redirect_stdout(output):
                self.assertEqual(source.main(['--source', 'synthetic.json']), expected)
            self.assertNotIn('PRIVATE', output.getvalue())
            if expected:
                self.assertNotIn('digest_carga', json.loads(output.getvalue()))

    def test_fields_cover_actual_native_publisher_without_importing_manager_or_application(self):
        tree = ast.parse((source.ROOT / 'gerenciar_switches.py').read_text(encoding='utf-8-sig'))
        method = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.FunctionDef) and node.name == '_status_cache_entry')
        returned = next(node.value for node in ast.walk(method) if isinstance(node, ast.Return))
        self.assertIsInstance(returned, ast.Dict)
        self.assertTrue({ast.literal_eval(key) for key in returned.keys} <= source.FIELDS)


if __name__ == '__main__':
    unittest.main()
