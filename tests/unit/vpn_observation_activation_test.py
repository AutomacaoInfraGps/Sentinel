from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_vpn_observation as migration
from services import vpn_observation_repository as repository, vpn_observation_storage as storage
from tests.unit.vpn_observation_source_test import group, NOW, state, encode


class VPNObservationActivationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'))
        self.payload = group()
        self.digest = migration.source.simulate(self.payload, now=NOW)['digest_carga']
        self.read = self.enterContext(patch.object(migration, 'read_bundle', return_value=self.payload))
        self.live = self.enterContext(patch.object(migration.source, 'read', return_value=encode(state())))
        self.repo = Mock()
        self.enterContext(patch.object(repository, 'VPNObservationRepository', return_value=self.repo))
        self.enabled = self.enterContext(patch.object(storage, 'enabled', return_value=False))
        self.stopped = self.enterContext(patch('scripts.database.migrate_vm_runtime.require_stopped_web'))

    def run_cli(self, args):
        with redirect_stdout(io.StringIO()) as output:
            status = migration.main(args)
        return status, json.loads(output.getvalue())

    def apply_args(self):
        return ['--apply', '--source', 'frozen.json', '--expected-digest', self.digest,
                '--writers-stopped', '--runtime-account-confirmed']

    def test_apply_requires_digest_confirmations_old_backend_and_stopped_web_before_sql(self):
        args = self.apply_args()
        for invalid in (args[:-1], args[:-2], args[:4] + ['a' * 64] + args[5:]):
            status, result = self.run_cli(invalid)
            self.assertEqual(status, 1)
            self.assertFalse(result['resultado_de_commit_incerto_possivel'])
        self.enabled.return_value = True
        self.assertEqual(self.run_cli(args)[0], 1)
        self.enabled.return_value = False
        self.stopped.side_effect = RuntimeError('PRIVATE_STOP')
        status, result = self.run_cli(args)
        self.assertEqual(result['etapa'], 'verificacao_web_parada')
        self.repo.initialize.assert_not_called()

    def test_apply_rechecks_frozen_and_live_group_in_transaction_and_reports_commit(self):
        def initialize(payload, *, verify_source):
            self.assertTrue(verify_source())
            return repository.ObservationSnapshot(1, deepcopy(payload))
        self.repo.initialize.side_effect = initialize
        status, result = self.run_cli(self.apply_args())
        self.assertEqual(status, 0)
        self.assertTrue(result['commit_executado'])
        self.assertTrue(result['projecao_normalizada_conferida'])
        self.assertEqual(self.live.call_count, 2)
        self.repo.initialize.assert_called_once()
        self.assertFalse(result['backend_alterado'])

    def test_changed_vpn_group_blocks_apply_but_unrelated_shared_changes_do_not(self):
        self.live.return_value = encode(state(group([])))
        self.assertEqual(self.run_cli(self.apply_args())[0], 1)
        self.repo.initialize.assert_not_called()
        self.live.return_value = encode(state(other={'another_domain': 'changed'}))
        self.assertTrue(migration.verify_live(Path('frozen.json'), self.payload))

    def test_commit_failure_is_sanitized_and_requires_readonly_conference(self):
        self.repo.initialize.side_effect = RuntimeError('PRIVATE_SQL_ERROR')
        status, result = self.run_cli(self.apply_args())
        self.assertEqual(status, 1)
        self.assertTrue(result['resultado_de_commit_incerto_possivel'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.repo.initialize.assert_called_once()

    def test_database_conference_does_not_read_shared_file_or_backend_flags(self):
        self.repo.read_validated.return_value = repository.ObservationSnapshot(1, self.payload)
        status, result = self.run_cli(['--check-database'])
        self.assertEqual(status, 0)
        self.assertTrue(result['relatorio_sql_validado'])
        self.read.assert_not_called()
        self.live.assert_not_called()
        self.enabled.assert_not_called()
        self.repo.initialize.assert_not_called()

    def test_only_typed_absent_authority_can_be_reported_as_empty(self):
        self.repo.read_validated.side_effect = repository.VPNObservationError('nao_inicializado')
        status, result = self.run_cli(['--check-database'])
        self.assertEqual(status, 0)
        self.assertTrue(result['destino_vazio'])
        self.repo.read_validated.side_effect = repository.VPNObservationError('conflito')
        self.assertEqual(self.run_cli(['--check-database'])[0], 1)
        self.repo.read_validated.side_effect = repository.VPNObservationError('nao_inicializado')
        self.assertEqual(self.run_cli(['--check-database', '--verify-source', '--source', 'frozen.json'])[0], 1)


if __name__ == '__main__':
    unittest.main()
