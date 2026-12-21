from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

from scripts.database import sync_regional_metadata_catalog as module
from services import regional_structure_storage as storage
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot


class RegionalMetadataPrimaryAuditTest(unittest.TestCase):
    def setUp(self):
        self.payload = {
            'regionais': {
                'REG_PRIVATE': {'nome': 'NAME_PRIVATE', 'descricao': '', 'estado': 'SP', 'uf': 'SP'},
                'REG_OTHER': {'nome': 'OTHER_PRIVATE', 'descricao': 'ADDRESS_PRIVATE',
                              'estado': 'SP', 'uf': 'SP'},
            },
            'configuracao': {'ultima_atualizacao': '2026-12-17T09:00:00-03:00'},
        }
        self.repo = Mock()
        self.repo.read.return_value = StructureSnapshot(93, self.payload)
        self.repo_patch = patch('services.regional_structure_repository.RegionalStructureRepository',
                                return_value=self.repo)
        self.repo_patch.start()
        self.addCleanup(self.repo_patch.stop)

    def test_blank_description_is_reported_without_normalizing_or_writing(self):
        before = deepcopy(self.payload)
        report = module.inspect_primary_metadata()
        self.assertEqual(report['revisao_catalogo_regional'], 93)
        self.assertEqual(report['regionais'], 2)
        self.assertEqual(report['campos_por_situacao']['descricao'],
                         {'texto_vazio': 1, 'texto_preenchido': 1})
        self.assertEqual(report['regionais_incompativeis_com_espelho_legado'], 1)
        self.assertFalse(report['equivalencia_com_espelho_legado_validada'])
        self.assertFalse(report['gravacoes_executadas'])
        self.assertEqual(self.payload, before)
        self.assertEqual(self.repo.method_calls, [unittest.mock.call.read()])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_other_optional_field_states_are_distinct_and_preserved(self):
        del self.payload['regionais']['REG_PRIVATE']['descricao']
        self.payload['regionais']['REG_OTHER']['descricao'] = None
        report = module.inspect_primary_metadata()
        self.assertEqual(report['campos_por_situacao']['descricao'], {'ausente': 1, 'nulo': 1})
        self.assertEqual(report['regionais_incompativeis_com_espelho_legado'], 2)

    def test_current_primary_never_uses_json_vault_or_legacy_projection(self):
        output = StringIO()
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                patch.object(storage, 'enabled', return_value=True), \
                patch('services.operational_regional_metadata.read_current_catalog',
                      side_effect=AssertionError('legacy capture')), \
                patch.object(module, 'inspect_catalog', side_effect=AssertionError('legacy SQL')), \
                patch('pathlib.Path.read_bytes', side_effect=AssertionError('JSON')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('vault')), \
                redirect_stdout(output):
            self.assertEqual(module.main(['--current']), 0)
        self.assertTrue(json.loads(output.getvalue())['cadastro_sql_validado'])
        self.repo.read.assert_called_once_with()

    def test_sql_failure_never_reports_success_or_falls_back(self):
        self.repo.read.side_effect = RegionalStructureError('indisponivel')
        output, error = StringIO(), StringIO()
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                patch.object(storage, 'enabled', return_value=True), \
                redirect_stdout(output), redirect_stderr(error):
            self.assertEqual(module.main(['--current']), 1)
        self.assertEqual(output.getvalue(), '')

    def test_apply_current_remains_rejected_before_any_sql_read(self):
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), redirect_stderr(StringIO()):
            self.assertEqual(module.main(['--current', '--apply']), 1)
        self.repo.read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
