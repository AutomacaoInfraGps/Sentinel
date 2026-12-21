from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import rehearse_regional_access_consumers as rehearsal
from services.regional_access_repository import RegionalAccessError, RegionalAccessRepository
from tests.unit.regional_access_repository_test import Model


class RegionalAccessRuntimeRehearsalTest(unittest.TestCase):
    def test_real_consumer_flows_with_transactional_model(self):
        model = Model()
        repo = RegionalAccessRepository(connection_factory=model.connection)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', return_value=[]):
            result = rehearsal.exercise(repo, Path(directory))
        self.assertTrue(result['auditoria_e_vinculos_na_mesma_revisao'])
        self.assertTrue(result['disputa_entre_conexoes_conferida'])
        self.assertTrue(result['falha_de_auditoria_preserva_estado'])
        self.assertTrue(result['outras_tabelas_preservadas'])
        self.assertEqual(result['revisao_final'], 7)

    def test_other_table_change_fails_rehearsal(self):
        repo = RegionalAccessRepository(connection_factory=Model().connection)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', side_effect=[[], [
                    {'schema':'operacional','table':'OTHER','rows':1}]]):
            with self.assertRaises(RegionalAccessError): rehearsal.exercise(repo, Path(directory))

    def test_existing_authority_is_never_overwritten(self):
        model = Model()
        repo = RegionalAccessRepository(connection_factory=model.connection)
        repo.initialize(rehearsal.synthetic_payload())
        before = model.row
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(RegionalAccessError):
            rehearsal.exercise(repo, Path(directory))
        self.assertEqual(model.row, before)

    def test_production_or_different_isolate_rejected_before_connect(self):
        for name in ('sentinel', 'postgres', 'sentinel_restorecheck_20261221',
                     'sentinel_regional_access_rehearsal_20261221_164001_215;DROP'):
            with self.assertRaises(RegionalAccessError): rehearsal.isolated_repository(name)


if __name__ == '__main__':
    unittest.main()
