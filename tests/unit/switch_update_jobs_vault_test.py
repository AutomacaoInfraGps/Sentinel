import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services.switch_update_jobs_repository import SwitchJobsError, reference
from services.switch_update_jobs_vault import SwitchJobsVault, JobsMachineProtector


class TestProtector:
    name = 'test-only'

    def protect(self, value):
        return bytes(x ^ 173 for x in value.encode('utf-8'))

    def unprotect(self, value):
        return bytes(x ^ 173 for x in value).decode('utf-8')


class SwitchJobsVaultTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.vault = SwitchJobsVault(self.directory, protector=TestProtector(), directory_guard=lambda p: True)
        self.ref = reference('job-1', 'username')

    def test_exact_username_roundtrip_and_no_plaintext(self):
        self.assertEqual(self.vault.prepare_usernames([(self.ref, '  tecnico-privado  ')]), 1)
        self.assertEqual(self.vault.username(self.ref), '  tecnico-privado  ')
        raw = (self.directory / 'credentials.json').read_text()
        self.assertNotIn('tecnico-privado', raw)
        self.assertEqual(json.loads(raw)['protection'], 'test-only')

    def test_repeated_preparation_does_not_rewrite_file(self):
        values = [(self.ref, 'private')]
        self.vault.prepare_usernames(values)
        path = self.directory / 'credentials.json'
        original = path.read_bytes()
        self.assertEqual(self.vault.prepare_usernames(values), 0)
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(self.vault.verify_usernames(values))

    def test_conflict_preserves_all_entries(self):
        self.vault.prepare_usernames([(self.ref, 'original')])
        path = self.directory / 'credentials.json'
        original = path.read_bytes()
        with self.assertRaises(SwitchJobsError) as caught:
            self.vault.prepare_usernames([(reference('job-2', 'username'), 'new'), (self.ref, 'different')])
        self.assertEqual(caught.exception.code, 'conflito')
        self.assertEqual(path.read_bytes(), original)

    def test_password_blob_preserved_without_inner_decryption(self):
        blob = b'opaque-dpapi-blob\x00\xff'
        user, password = self.vault.prepare_job('job-1', 'private', blob)
        self.assertEqual(self.vault.username(user), 'private')
        self.assertEqual(self.vault.password_blob(password), blob)
        self.assertEqual(self.vault.prepare_job('job-1', 'private', blob), (user, password))

    def test_guard_denial_never_creates_vault_or_lock(self):
        with self.assertRaises(SwitchJobsError):
            SwitchJobsVault(self.directory, protector=TestProtector(), directory_guard=lambda p: False)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_guard_is_rechecked_before_reads_and_writes(self):
        self.vault._guard = lambda p: False
        with self.assertRaises(SwitchJobsError):
            self.vault.prepare_usernames([(self.ref, 'private')])
        with self.assertRaises(SwitchJobsError):
            self.vault.username(self.ref)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_invalid_namespace_and_duplicate_input_are_rejected(self):
        for values in ([('another/ref', 'private')], [(self.ref, 'a'), (self.ref, 'a')],
                       [(reference('job-1', 'password'), 'a')], [(self.ref, '')]):
            with self.subTest(values=values), self.assertRaises(SwitchJobsError):
                self.vault.prepare_usernames(values)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_encryption_failure_writes_no_partial_batch(self):
        with patch.object(self.vault._store.protector, 'protect', side_effect=RuntimeError('PRIVATE')):
            with self.assertRaises(SwitchJobsError) as caught:
                self.vault.prepare_usernames([(self.ref, 'private')])
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertFalse((self.directory / 'credentials.json').exists())

    def test_wrong_protector_and_corruption_fail_closed(self):
        self.vault.prepare_usernames([(self.ref, 'private')])
        path = self.directory / 'credentials.json'
        original = json.loads(path.read_text())
        for mutation in ('protection', 'ciphertext'):
            data = json.loads(json.dumps(original))
            if mutation == 'protection':
                data['protection'] = 'windows-dpapi-current-user'
            else:
                data['entries'][self.ref]['ciphertext'] = '!'
            path.write_text(json.dumps(data))
            with self.subTest(mutation=mutation), self.assertRaises(SwitchJobsError):
                self.vault.username(self.ref)

    def test_missing_reference_has_safe_error(self):
        with self.assertRaises(SwitchJobsError) as caught:
            self.vault.username(self.ref)
        self.assertEqual(caught.exception.code, 'credenciais_pendentes')

    def test_existing_password_conflict_does_not_replace_username(self):
        self.vault.prepare_job('job-1', 'original', b'blob')
        with self.assertRaises(SwitchJobsError):
            self.vault.prepare_job('job-1', 'changed', b'different')
        self.assertEqual(self.vault.username(self.ref), 'original')
        self.assertEqual(self.vault.password_blob(reference('job-1', 'password')), b'blob')

    def test_machine_scope_and_entropy_match_scheduler(self):
        self.assertEqual(JobsMachineProtector._ENTROPY, b'ATT-Switches/scheduler/v0.1')
        self.assertEqual(JobsMachineProtector._PROTECT_FLAGS, 5)

    def test_final_password_cleanup_keeps_historical_username(self):
        user, password = self.vault.prepare_job('job-1', 'historical', b'blob')
        self.assertEqual(self.vault.discard_passwords([password]), 1)
        self.assertEqual(self.vault.discard_passwords([password]), 0)
        self.assertEqual(self.vault.username(user), 'historical')
        with self.assertRaises(SwitchJobsError):
            self.vault.password_blob(password)
        with self.assertRaises(SwitchJobsError):
            self.vault.discard_passwords([user])

    def test_username_batch_rechecks_policy_once_and_preserves_exact_values(self):
        second = reference('job-2', 'username')
        self.vault.prepare_usernames([(self.ref, ' a '), (second, 'b')])
        from unittest.mock import Mock
        self.vault._guard = Mock(return_value=True)
        self.assertEqual(self.vault.usernames([self.ref, second]), {self.ref: ' a ', second: 'b'})
        self.vault._guard.assert_called_once()


if __name__ == '__main__':
    unittest.main()
