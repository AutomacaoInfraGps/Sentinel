from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import unittest
from unittest.mock import patch

from scripts.database import audit_firewall_observation_source as source
from tests.unit.firewall_observation_repository_test import sample


class FirewallObservationSourceTest(unittest.TestCase):
    def test_complete_simulation_preserves_evidence_without_exporting_identity_or_recalculating(self):
        payload = sample()
        before = deepcopy(payload)
        report = source.simulate(json.dumps(payload).encode())
        self.assertEqual(payload, before)
        self.assertEqual((report['regionais'], report['firewalls'], report['licencas']), (1, 1, 1))
        self.assertEqual(report['licencas_com_dados_anteriores'], 1)
        self.assertEqual(report['licencas_com_indisponibilidade_declarada'], 1)
        self.assertEqual(report['publicacao'], 'sem_fuso')
        self.assertEqual(report['avaliacoes_firmware_presentes'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertNotIn('192.0.2.1', json.dumps(report))
        for name in ('postgresql_acessado', 'cofre_acessado', 'aplicativo_importado',
                     'coletor_executado', 'equipamentos_consultados', 'arquivos_modificados', 'backend_alterado'):
            self.assertFalse(report[name])

    def test_digest_is_canonical_but_includes_order_and_previous_evidence(self):
        payload = sample()
        first = source.simulate(json.dumps(payload).encode())['digest_carga']
        self.assertEqual(first, source.simulate(json.dumps(payload, sort_keys=True, indent=2).encode())['digest_carga'])
        payload['firewalls_por_regional']['REG_TEST'][0]['licencas'][0]['dados_anteriores'] = False
        self.assertNotEqual(first, source.simulate(json.dumps(payload).encode())['digest_carga'])

    def test_unknown_fields_are_reported_without_exporting_names_or_creating_digest(self):
        payload = sample()
        payload['PRIVATE_FIELD'] = 'PRIVATE_SECRET'
        payload['firewalls_por_regional']['REG_TEST'][0]['licencas'][0]['PRIVATE_FIELD'] = 'PRIVATE_SECRET'
        output = io.StringIO()
        with patch.object(source, '_read', return_value=json.dumps(payload).encode()), redirect_stdout(output):
            self.assertEqual(source.main([]), 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report['campos_desconhecidos']['raiz'], 1)
        self.assertEqual(report['campos_desconhecidos']['licencas'], 1)
        self.assertNotIn('digest_carga', report)
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_bad_json_duplicates_nonfinite_and_missing_envelope_fail(self):
        for raw in (b'', b'[]', b'{}', b'{"firewalls_por_regional":{},"firewalls_por_regional":{}}',
                    b'{"firewalls_por_regional":{},"total_firewalls":NaN}', b'\xff',
                    b' ' * (source.MAX_BYTES + 1)):
            with self.subTest(size=len(raw)), self.assertRaises((ValueError, UnicodeError)):
                source.load(raw)

    def test_empty_requires_explicit_confirmation_and_failed_collection_never_qualifies(self):
        raw = b'{"success":true,"firewalls_por_regional":{}}'
        with self.assertRaises(ValueError):
            source.simulate(raw)
        self.assertEqual(source.simulate(raw, allow_empty=True)['firewalls'], 0)
        payload = sample()
        payload['success'] = False
        with self.assertRaises(ValueError):
            source.simulate(json.dumps(payload).encode())

    def test_cli_only_reads_selected_source_twice_and_detects_changes(self):
        raw = json.dumps(sample()).encode()
        for effect, expected in (([raw, raw], 0), ([raw, b'{}'], 1), ([PermissionError('PRIVATE_PATH')], 1)):
            output = io.StringIO()
            with patch.object(source, '_read', side_effect=effect), redirect_stdout(output):
                self.assertEqual(source.main(['--source', 'synthetic.json']), expected)
            self.assertNotIn('PRIVATE', output.getvalue())
            if expected:
                self.assertNotIn('digest_carga', json.loads(output.getvalue()))


if __name__ == '__main__':
    unittest.main()
