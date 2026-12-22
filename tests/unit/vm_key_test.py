"""Real authenticated encryption and recovery with isolated synthetic Windows profiles."""

from copy import deepcopy
import io
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import manage_vm_key as cli
from scripts.database import migrate_vm_runtime as migration
from services import vm_key
from services.vm_repository import VMRepository, VMRepositoryError
from tests.unit import vm_repository_test as fixtures


class VMKeyTest(unittest.TestCase):
    def setUp(self):
        self.key = secrets.token_hex(32)
        self.old_profile = fixtures.MemoryProtector()
        self.new_profile = fixtures.MemoryProtector()
        self.bundle = vm_key.prepare_bundle(self.key, self.old_profile)
        self.codec = vm_key.from_bundle(self.bundle, self.old_profile)

    def test_key_is_not_present_in_serialized_bundle_or_object_repr(self):
        self.assertNotIn(self.key, json.dumps(self.bundle) + repr(self.codec))
        self.assertEqual(self.bundle['mechanism'], vm_key.MECHANISM)

    def test_real_encryption_preserves_unicode_quotes_and_whitespace(self):
        text = ' PRIVATE_\"\' $();` \u00e9 '
        blob = self.codec.protect(text)
        self.assertNotIn(text.encode(), blob)
        self.assertEqual(self.codec.unprotect(blob), text)
        self.assertNotEqual(self.codec.protect(text), blob)

    def test_lost_windows_profile_does_not_prevent_vault_key_recovery(self):
        blob = self.codec.protect('PRIVATE_password')
        with self.assertRaises(vm_key.VMKeyError):
            vm_key.from_bundle(self.bundle, self.new_profile)
        portable = vm_key.recovery_codec(self.bundle, self.key)
        self.assertEqual(portable.unprotect(blob), 'PRIVATE_password')
        new_bundle = vm_key.prepare_bundle(self.key, self.new_profile)
        self.assertEqual(vm_key.from_bundle(new_bundle, self.new_profile).unprotect(blob), 'PRIVATE_password')

    def test_recovery_does_not_call_or_require_old_dpapi_profile(self):
        with patch.object(self.old_profile, 'unprotect', side_effect=AssertionError('Lost profile')):
            vm_key.recovery_codec(self.bundle, self.key)

    def test_wrong_vault_key_or_tampered_ciphertext_is_rejected(self):
        with self.assertRaises(vm_key.VMKeyError):
            vm_key.recovery_codec(self.bundle, secrets.token_hex(32))
        blob = bytearray(self.codec.protect('PRIVATE'))
        blob[-10] ^= 1
        with self.assertRaises(vm_key.VMKeyError) as caught:
            self.codec.unprotect(blob)
        self.assertNotIn('PRIVATE', str(caught.exception))

    def test_short_passwords_whitespace_or_invalid_key_encoding_are_not_accepted(self):
        for value in ('password', 'a' * 63, 'z' * 64, self.key + ' ', b'0' * 64, None):
            with self.subTest(kind=type(value).__name__), self.assertRaises(vm_key.VMKeyError):
                vm_key.PortableProtector(value)

    def test_corrupt_version_scope_or_bundle_fields_fail_closed(self):
        for changes in ({'version': True}, {'version': 2}, {'mechanism': 'unknown'},
                        {'wrapped_key': 'invalid'}, {'recovery_check': 'invalid'}, {'extra': 'field'}):
            bundle = {**self.bundle, **changes}
            with self.assertRaises(vm_key.VMKeyError):
                vm_key.from_bundle(bundle, self.old_profile)

    def test_missing_runtime_key_never_creates_new_key_or_uses_direct_dpapi(self):
        with tempfile.TemporaryDirectory() as root, patch.object(vm_key, 'KEY_PATH', Path(root) / 'missing.json'):
            repo = VMRepository()
            with self.assertRaises(VMRepositoryError):
                repo._seal('vm-test', fixtures.module.VMCredentials('u', 'p'))
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_reading_metadata_still_does_not_need_key(self):
        db = fixtures.Database()
        repo = VMRepository(connection_factory=lambda **kwargs: db, protector=self.codec)
        repo.create(fixtures.catalog(), fixtures.CODE, credentials=fixtures.module.VMCredentials('u', 'p'))
        metadata_only = VMRepository(connection_factory=lambda **kwargs: db)
        with patch.object(vm_key, 'runtime_protector', side_effect=AssertionError('Key access forbidden')):
            self.assertEqual(len(metadata_only.list()), 1)

    def test_repository_access_recovers_without_rewriting_sql_blobs(self):
        db = fixtures.Database()
        repo = VMRepository(connection_factory=lambda **kwargs: db, protector=self.codec)
        expected = fixtures.module.VMCredentials('PRIVATE_USER', ' PRIVATE_PASSWORD ')
        repo.create(fixtures.catalog(), fixtures.CODE, credentials=expected)
        before = deepcopy(db.access)
        recovered = VMRepository(connection_factory=lambda **kwargs: db,
                                 protector=vm_key.recovery_codec(self.bundle, self.key))
        self.assertEqual(recovered.credentials('vm-original'), expected)
        self.assertEqual(db.access, before)
        self.assertEqual(db.access['vm-original'][0], vm_key.MECHANISM)

    def test_authenticated_envelope_still_refuses_swapping_credentials_between_vms(self):
        db = fixtures.Database()
        repo = VMRepository(connection_factory=lambda **kwargs: db, protector=self.codec)
        repo.create(fixtures.catalog(), fixtures.CODE, credentials=fixtures.module.VMCredentials('u', 'p'))
        repo.create(fixtures.catalog(id='other', ip='192.0.2.2'), fixtures.CODE)
        db.access['other'] = db.access['vm-original']
        with self.assertRaises(VMRepositoryError):
            repo.credentials('other')

    def test_initial_load_uses_portable_mechanism_and_can_be_audited_with_recovered_key(self):
        from tests.unit import vm_runtime_migration_test as m
        db = m.Database()
        repo = VMRepository(connection_factory=lambda **kwargs: db, protector=self.codec)
        snapshot = migration.build_snapshot(m.raw())
        migration.initialize(repo, snapshot, lambda: None)
        self.assertEqual(db.access['vm-original'][0], vm_key.MECHANISM)
        recovered = VMRepository(connection_factory=lambda **kwargs: db,
                                 protector=vm_key.recovery_codec(self.bundle, self.key))
        self.assertEqual(migration.inspect(recovered, check_credentials=True)['credenciais_decifradas_nesta_conta'], 1)

    def test_install_writes_only_wrapped_key_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as root, patch.object(vm_key, 'KEY_PATH', Path(root) / 'private/key.json'), \
                patch.object(cli, 'private_directory', side_effect=lambda path: path.mkdir()):
            cli.install(self.bundle)
            before = vm_key.KEY_PATH.read_bytes()
            self.assertNotIn(self.key.encode(), before)
            with self.assertRaises(vm_key.VMKeyError):
                cli.install(self.bundle)
            self.assertEqual(vm_key.KEY_PATH.read_bytes(), before)

    def test_read_bundle_rejects_missing_malformed_and_oversize_files(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'key.json'
            for content in (None, '{}', 'x' * 65537):
                if content is not None:
                    path.write_text(content)
                with self.assertRaises(vm_key.VMKeyError):
                    vm_key.read_bundle(path)

    def test_cli_recovery_check_does_not_use_dpapi_write_files_or_contact_sql(self):
        with patch.object(cli, 'read_key', return_value=self.key), \
                patch.object(vm_key, 'read_bundle', return_value=self.bundle), \
                patch.object(cli, 'install', side_effect=AssertionError('Write forbidden')), \
                patch('core.secret_store.DpapiCurrentUserProtector', side_effect=AssertionError('DPAPI forbidden')), \
                patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--check-recovery']), 0)
        report = json.loads(stream.getvalue())
        self.assertEqual(report['modo'], 'chave_do_cofre_confere_sem_dpapi')
        self.assertNotIn(self.key, stream.getvalue())

    def test_cli_wrong_key_never_installs_replacement(self):
        with patch.object(cli, 'read_key', return_value=secrets.token_hex(32)), \
                patch.object(vm_key, 'read_bundle', return_value=self.bundle), \
                patch.object(vm_key.KEY_PATH.__class__, 'exists', return_value=False), \
                patch.object(cli, 'install') as install, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--recover-new-profile', '--bundle', 'encrypted-backup.json']), 1)
        install.assert_not_called()

    def test_cli_installs_new_profile_with_same_vault_key(self):
        with patch.object(cli, 'read_key', return_value=self.key), \
                patch.object(vm_key, 'read_bundle', return_value=self.bundle), \
                patch.object(vm_key.KEY_PATH.__class__, 'exists', return_value=False), \
                patch('core.secret_store.DpapiCurrentUserProtector', return_value=self.new_profile), \
                patch.object(cli, 'install') as install, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--recover-new-profile', '--bundle', 'encrypted-backup.json']), 0)
        replacement = install.call_args.args[0]
        self.assertEqual(vm_key.from_bundle(replacement, self.new_profile).unprotect(self.codec.protect('test')), 'test')

    def test_cli_initialization_requires_legacy_and_never_exports_key(self):
        with patch.object(cli.vm_storage, 'enabled', return_value=False), \
                patch.object(vm_key.KEY_PATH.__class__, 'exists', return_value=False), \
                patch.object(cli, 'read_key', return_value=self.key), \
                patch('core.secret_store.DpapiCurrentUserProtector', return_value=self.old_profile), \
                patch.object(cli, 'install') as install, patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--initialize']), 0)
        self.assertNotIn(self.key, stream.getvalue())
        vm_key.recovery_codec(install.call_args.args[0], self.key)

    def test_active_sql_backend_blocks_initializing_a_different_key(self):
        with patch.object(cli.vm_storage, 'enabled', return_value=True), \
                patch.object(cli, 'read_key') as prompt, patch.object(cli, 'install') as install, \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--initialize']), 1)
        prompt.assert_not_called()
        install.assert_not_called()

    def test_hidden_prompt_refuses_redirected_input_and_mismatched_confirmation(self):
        with patch('sys.stdin.isatty', return_value=False), self.assertRaises(vm_key.VMKeyError):
            cli.read_key()
        with patch('sys.stdin.isatty', return_value=True), patch('sys.stderr.isatty', return_value=True), \
                patch.object(cli, '_prompt', side_effect=[self.key, 'wrong']), self.assertRaises(vm_key.VMKeyError):
            cli.read_key()

    def test_masked_typing_and_paste_never_echo_key(self):
        for events, paste in ((list(self.key + '\r'), lambda: ''), (['\x16', '\r'], lambda: self.key)):
            output = io.StringIO()
            sequence = iter(events)
            value = cli.masked_input('Prompt: ', lambda: next(sequence), paste, output.write)
            self.assertEqual(value, self.key)
            self.assertEqual(output.getvalue(), 'Prompt: ' + '*' * 64 + '\n')
            self.assertNotIn(self.key, output.getvalue())

    def test_masked_backspace_and_extended_keys(self):
        sequence = iter(['x', '\b', '\x00', 'K', 'a', '\r'])
        output = io.StringIO()
        value = cli.masked_input('', lambda: next(sequence), lambda: '', output.write)
        self.assertEqual(value, 'a')
        self.assertEqual(output.getvalue(), '*\b \b*\n')

    def test_masked_cancel_and_oversized_paste_have_safe_errors(self):
        for events, paste in ((['\x03'], lambda: ''), (['\x16'], lambda: self.key * 3)):
            sequence = iter(events)
            with self.assertRaises(cli.SetupError) as caught:
                cli.masked_input('', lambda: next(sequence), paste, lambda text: None)
            self.assertNotIn(self.key, str(caught.exception))

    def test_invalid_format_reports_reason_before_second_prompt(self):
        with patch('sys.stdin.isatty', return_value=True), patch('sys.stderr.isatty', return_value=True), \
                patch.object(cli, '_prompt', return_value='ordinary_PASSWORD') as prompt:
            with self.assertRaises(cli.SetupError) as caught:
                cli.read_key()
        self.assertEqual(caught.exception.code, 'formato_invalido')
        self.assertNotIn('ordinary_PASSWORD', str(caught.exception))
        prompt.assert_called_once()

    def test_valid_input_only_mode_never_reads_or_writes_files_or_uses_dpapi(self):
        with patch.object(cli, 'read_key', return_value=self.key), \
                patch.object(vm_key, 'read_bundle', side_effect=AssertionError('File forbidden')), \
                patch.object(cli, 'install', side_effect=AssertionError('Write forbidden')), \
                patch('core.secret_store.DpapiCurrentUserProtector', side_effect=AssertionError('DPAPI forbidden')), \
                patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--validate-input']), 0)
        self.assertEqual(json.loads(stream.getvalue())['modo'], 'formato_e_confirmacao_validos')

    def test_cli_reports_specific_input_reason_without_secret_or_raw_exception(self):
        with patch.object(cli, 'read_key', side_effect=cli.SetupError('confirmacao_divergente')), \
                patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--validate-input']), 1)
        report = json.loads(stream.getvalue())
        self.assertEqual(report['codigo'], 'confirmacao_divergente')
        self.assertEqual(report['etapa'], 'entrada_chave')

    def test_unexpected_error_is_sanitized_but_retains_stage(self):
        with patch.object(cli, 'read_key', side_effect=RuntimeError('PRIVATE_exception')), \
                patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--validate-input']), 1)
        self.assertNotIn('PRIVATE', stream.getvalue())
        self.assertEqual(json.loads(stream.getvalue())['etapa'], 'entrada_chave')

    def test_schema_change_requires_empty_tables_and_does_not_expand_grants(self):
        sql = (cli.ROOT / 'scripts/database/sql/038_vm_recoverable_access.sql').read_text()
        for table in migration.TABLES:
            self.assertIn('EXISTS(SELECT 1 FROM operacional.' + table + ')', sql)
        self.assertIn('ACCESS EXCLUSIVE MODE', sql)
        self.assertIn("CHECK (mecanismo='fernet-recoverable-v1')", sql)
        self.assertNotIn('GRANT ', sql)


if __name__ == '__main__':
    unittest.main()
