from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import simulate_access_review_configuration as simulation
from services import access_review_configuration_repository as repository
from tests.unit.access_review_configuration_repository_test import sample


class ConfigurationSimulationTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        (self.root/'config').mkdir()
        self.payload=sample()
        for name,value in self.payload.items():
            if value is not None:
                (self.root/'config'/f'{name}.json').write_text(json.dumps(value),encoding='utf-8-sig')

    def test_readonly_roundtrip_and_sanitized_summary_preserve_five_present_one_absent(self):
        before={p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with patch.object(repository.AccessReviewConfigurationRepository,'initialize',side_effect=AssertionError('No SQL')):
            payload=simulation.read_sources(self.root)
            report=simulation.summarize(payload)
        self.assertEqual(payload,self.payload)
        self.assertEqual(report['fontes_presentes'],5)
        self.assertEqual(report['fontes_ausentes'],['sharepoint'])
        self.assertNotIn('PRIVATE',json.dumps(report))
        self.assertFalse(report['postgresql_acessado'])
        self.assertEqual(before,{p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_file_appearance_or_content_change_between_captures_is_rejected(self):
        first=simulation.capture(self.root)
        for name,replacement in [('sharepoint',b'{"enabled":false}'),('notifications',b'{"sino_habilitado":false}')]:
            changed=deepcopy(first); changed[name]=replacement
            with patch.object(simulation,'capture',side_effect=[first,changed]):
                with self.assertRaises(repository.ConfigurationStoreError) as raised:
                    simulation.read_sources(self.root)
                self.assertEqual(raised.exception.code,'conflito')

    def test_duplicate_or_nonfinite_or_missing_required_settings_do_not_prepare_load(self):
        target=self.root/'config/auditorias.json'
        for raw in ('{"tentativas":2,"tentativas":3}', '{"tentativas":NaN}', 'null', '[]'):
            target.write_text(raw)
            with self.assertRaises((ValueError,repository.ConfigurationStoreError)):
                simulation.read_sources(self.root)
        target.unlink()
        with self.assertRaises(repository.ConfigurationStoreError):
            simulation.read_sources(self.root)

    def test_main_failure_does_not_export_exception_detail(self):
        with patch.object(simulation,'read_sources',side_effect=RuntimeError('PRIVATE_SECRET')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(simulation.main(),1)
        report=json.loads(output.getvalue())
        self.assertEqual(report['codigo'],'dados_invalidos')
        self.assertNotIn('PRIVATE',output.getvalue())

    def test_present_null_file_is_not_reinterpreted_as_absence(self):
        (self.root/'config/sharepoint.json').write_text('null')
        with self.assertRaises(repository.ConfigurationStoreError):simulation.read_sources(self.root)

    def test_main_confirms_second_read_only_after_successful_capture(self):
        with patch.object(simulation,'read_sources',return_value=self.payload), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(simulation.main(),0)
        report=json.loads(output.getvalue())
        self.assertTrue(report['segunda_leitura_integral_confere'])
        self.assertTrue(report['digest_nao_substitui_comparacao_integral'])
        self.assertNotIn('PRIVATE',output.getvalue())

    def test_schema_is_inactive_and_targets_only_expected_instance(self):
        schema=(Path(__file__).resolve().parents[2]/'scripts/database/sql/054_access_review_configuration_repository.sql').read_text()
        self.assertIn('inet_server_port() IS DISTINCT FROM 5433',schema)
        self.assertIn('E:/Sentinel/PostgreSQL/data',schema)
        self.assertIn('sentinel_access_review_config_rehearsal_',schema)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api',schema)
        self.assertNotIn('GRANT DELETE',schema)


if __name__ == '__main__':
    unittest.main()
