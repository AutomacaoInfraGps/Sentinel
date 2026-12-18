import ast
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts.database import rehearse_switch_jobs_session as rehearsal
from services.switch_update_jobs_repository import COLUMNS
from tests.unit.switch_update_jobs_session_test import Connection, Vault
from services.switch_update_jobs_session import SwitchJobsSession


class SwitchJobsSessionRehearsalTest(unittest.TestCase):
    def test_synthetic_fixture_has_exact_native_columns_and_no_real_target(self):
        row = rehearsal.synthetic_job()
        self.assertEqual(tuple(row), COLUMNS['jobs'])
        self.assertEqual(row['host'], 'rehearsal.invalid')
        self.assertEqual(row['url'], 'https://rehearsal.invalid')
        self.assertEqual(row['credential_ref'], b'opaque')

    def test_fixture_insert_uses_vault_and_bound_parameters(self):
        from contextlib import contextmanager
        db, vault = Connection(), Vault()

        @contextmanager
        def factory(**kwargs):
            yield db
        session = SwitchJobsSession(vault, connection_factory=factory, identity_validator=lambda c: None)
        try:
            rehearsal.insert(session)
            query, params = next((q, p) for q, p in db.events if q.startswith('INSERT'))
            self.assertIn('operacional.switch_update_jobs', query)
            self.assertIn('user-ref', params)
            self.assertIn('password-ref', params)
            self.assertNotIn('synthetic-user', params)
            self.assertNotIn(b'opaque', params)
        finally:
            session.close()

    def test_environment_rejection_happens_before_password_and_db(self):
        with patch.object(rehearsal.recovery, 'runtime_guard', side_effect=RuntimeError()), \
             patch.object(rehearsal.recovery, 'admin_password') as password, \
             patch.object(rehearsal, 'run') as run, patch('builtins.print'):
            self.assertEqual(rehearsal.main(), 1)
            password.assert_not_called()
            run.assert_not_called()

    def test_script_never_imports_scheduler_or_accepts_destination_parameter(self):
        text = Path(rehearsal.__file__).read_text(encoding='utf-8')
        tree = ast.parse(text)
        imports = [node.module or '' for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        self.assertFalse(any('switch_update_v01' in module for module in imports))
        self.assertNotIn('argparse', text)
        self.assertIn('ALLOW_CONNECTIONS false', text)
        self.assertIn('REVOKE CONNECT ON DATABASE', text)
        self.assertIn('SET LOCAL ROLE sentinel_collector', text)
        self.assertNotIn('DROP DATABASE', text)


if __name__ == '__main__':
    unittest.main()
