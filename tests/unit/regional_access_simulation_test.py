from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import simulate_regional_access as simulation
from services import regional_access_repository as repository
from tests.unit.regional_access_repository_test import sample


class RegionalAccessSimulationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root/'output').mkdir()
        (self.root/'regional_access.py').write_text("raise RuntimeError('PRIVATE_NEVER_EXECUTE')\n"
            "GROUP_REGIONALS={'GGS_SUPORTE_PRIVATE':{'REG_OTHER','REG_PRIVATE'}}\n", encoding='utf-8')
        self.paths = {}
        for key, kind in (('mappings', 'vinculos_exclusoes'), ('discovered', 'grupos_descobertos'),
                          ('audit', 'auditoria_administrativa')):
            path = self.root/'output'/simulation.source.FILES[kind]
            path.write_text(json.dumps(sample()[key]), encoding='utf-8')
            self.paths[key] = path

    def test_sources_are_preserved_without_app_import_and_output_has_no_private_values(self):
        before = {path: path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        payload = simulation.read_sources(self.root)
        expected = sample()
        expected['base'] = {group: sorted(codes) for group, codes in expected['base'].items()}
        self.assertEqual(payload, expected)
        report = simulation.summarize(payload)
        self.assertTrue(report['validacao_completa_confirmada'])
        self.assertEqual(report['base_estatica']['vinculos'], 2)
        self.assertEqual(report['auditoria_administrativa']['eventos'], 1)
        self.assertFalse(report['postgresql_acessado'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_source_change_between_reads_refuses_load_candidate(self):
        original = simulation.source.read_file
        reads = []
        def read(root, path):
            reads.append(path)
            value = original(root, path)
            return value+b' ' if len(reads) > 4 and path == self.paths['audit'] else value
        with patch.object(simulation.source, 'read_file', side_effect=read), \
                self.assertRaises(repository.RegionalAccessError) as caught:
            simulation.read_sources(self.root)
        self.assertEqual(caught.exception.code, 'conflito')

    def test_missing_bom_duplicate_unknown_or_future_static_shape_never_become_empty_grants(self):
        path = self.paths['mappings']
        original = path.read_bytes()
        path.unlink()
        with self.assertRaises(FileNotFoundError): simulation.read_sources(self.root)
        for raw in (b'\xef\xbb\xbf'+original, b'{"mappings":{},"mappings":{}}',
                    b'{"password":"PRIVATE"}'):
            path.write_bytes(raw)
            with self.assertRaises(Exception): simulation.read_sources(self.root)
        path.write_bytes(original)
        (self.root/'regional_access.py').write_text("GROUP_REGIONALS={'GGS_SUPORTE_PRIVATE':['REG_PRIVATE']}\n")
        with self.assertRaises(repository.RegionalAccessError): simulation.read_sources(self.root)

    def test_dates_and_event_order_are_not_rewritten(self):
        payload = sample()
        second = deepcopy(payload['audit']['events'][0]); second['timestamp'] = '1999-01-01T00:00:00'
        payload['audit']['events'].append(second)
        self.paths['audit'].write_text(json.dumps(payload['audit']))
        self.assertEqual(simulation.read_sources(self.root)['audit'], payload['audit'])

    def test_cli_failure_does_not_export_raw_error_or_source_data(self):
        from contextlib import redirect_stdout
        import io
        with patch.object(simulation, 'read_sources', side_effect=RuntimeError('PRIVATE_SECRET')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(simulation.main(), 1)
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertFalse(json.loads(output.getvalue())['postgresql_acessado'])


if __name__ == '__main__':
    unittest.main()
