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

    def test_complete_business_flow_also_passes_native_query_translation(self):
        # SQLite supplies the existing business-flow oracle here; every actual
        # application query is first validated by the PostgreSQL translator.
        # This does not claim to exercise a PostgreSQL server locally.
        from services.switch_update_jobs_session import translate, SwitchJobsSession
        from tests.unit.switch_update_jobs_session_test import Vault
        seen = []
        preparer = object.__new__(SwitchJobsSession)
        preparer.vault = Vault()

        class CheckedConnection:
            def __init__(self, db):
                self.db = db

            def check(self, query, params):
                if query.lstrip().upper().startswith(('SELECT', 'INSERT', 'UPDATE', 'DELETE')):
                    seen.append(translate(query, params))
                    preparer._prepare_insert(query, params)

            def execute(self, query, params=()):
                self.check(query, params)
                return self.db.execute(query, params)

            def executemany(self, query, params):
                values = list(params)
                for row in values:
                    self.check(query, row)
                return self.db.executemany(query, values)

            def commit(self):
                return self.db.commit()

            def rollback(self):
                return self.db.rollback()

            def close(self):
                self.db.close()

        class CheckedScheduler(SwitchUpdateScheduler):
            def _connect(self):
                return CheckedConnection(super()._connect())

        with tempfile.TemporaryDirectory() as directory:
            with patch('services.switch_update_jobs_storage.enabled', return_value=False):
                report = rehearsal.exercise_scheduler(Path(directory), CheckedScheduler,
                                                      XorProtector(), expect_no_sqlite=False)
        self.assertEqual(report['execucoes_sinteticas'], 6)
        self.assertGreater(len(seen), 50)
        self.assertTrue(any('servico reiniciou' in query and ';' in query for query in seen))


if __name__ == '__main__':
    unittest.main()
