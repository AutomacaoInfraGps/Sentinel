from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import rehearse_switch_jobs_scheduler as rehearsal
from services.switch_update_v01.scheduler import SwitchUpdateScheduler
from tests.unit.switch_update_scheduler_test import XorProtector


class SwitchJobsSchedulerRehearsalTest(unittest.TestCase):
    def test_synthetic_scenarios_match_existing_scheduler_before_native_run(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('services.switch_update_jobs_storage.enabled', return_value=False):
                result = rehearsal.exercise_scheduler(Path(directory), SwitchUpdateScheduler,
                                                       XorProtector(), expect_no_sqlite=False)
            self.assertTrue(result['scheduler_retry_core_tres_tentativas'])
            self.assertTrue(result['scheduler_historico_e_filtro'])
            self.assertEqual(result['execucoes_sinteticas'], 6)

    def test_environment_rejected_before_password_and_native_run(self):
        with patch.object(rehearsal.native.recovery, 'runtime_guard', side_effect=RuntimeError()), \
             patch.object(rehearsal.native.recovery, 'admin_password') as password, \
             patch.object(rehearsal.native, 'run') as run, patch('builtins.print'):
            self.assertEqual(rehearsal.main(), 1)
            password.assert_not_called()
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
