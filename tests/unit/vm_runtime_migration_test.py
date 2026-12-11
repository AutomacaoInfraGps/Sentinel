"""Initial VM load/inspection: modeled SQL transactions, no real secrets or devices."""

from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import migrate_vm_runtime as migration
from services.vm_repository import VMRepository, VMRepositoryError
from tests.unit import vm_repository_test as fixtures


def source(**changes):
    return {**fixtures.catalog(), 'username': 'PRIVATE_USER', 'password': ' PRIVATE_PASSWORD ',
            'status': 'Unknown', 'last_check': None, **changes}


def raw(*records):
    return json.dumps(records or [source()]).encode()


class Database(fixtures.Database):
    def __init__(self):
        super().__init__()
        self.marker = None
        self.lock_available = True
        self.fail_marker = False

    def __enter__(self):
        self.before_marker = deepcopy(self.marker)
        return super().__enter__()

    def __exit__(self, kind, value, traceback):
        if kind or self.commit_failure:
            self.marker = self.before_marker
            self.activation = (1,) if self.marker else None
        return super().__exit__(kind, value, traceback)

    def execute(self, sql, params=None):
        if sql.startswith('SELECT pg_try_advisory_xact_lock'):
            self.queries.append((sql, params))
            self.result = (self.lock_available,)
        elif sql.startswith('SELECT count(*) FROM operacional.vm_runtime_'):
            table = sql.split('operacional.')[1]
            values = {'vm_runtime_cadastro': self.rows, 'vm_runtime_declaracoes': self.declarations,
                      'vm_runtime_acesso': self.access, 'vm_runtime_ativacao': [self.marker] if self.marker else []}
            self.queries.append((sql, params))
            self.result = (len(values[table]),)
        elif sql.startswith('INSERT INTO operacional.vm_runtime_ativacao'):
            if self.fail_marker or self.marker:
                raise RuntimeError('PRIVATE marker failure')
            self.marker = (1, params[0])
            self.activation = (1,)
            self.queries.append((sql, params))
        elif sql.startswith('SELECT version,digest_inicial FROM operacional.vm_runtime_ativacao'):
            self.result = self.marker
            self.queries.append((sql, params))
        else:
            super().execute(sql, params)


class VMRuntimeMigrationTest(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.factory = MagicMock(return_value=self.db)
        self.protector = fixtures.MemoryProtector()
        self.repo = VMRepository(connection_factory=self.factory, protector=self.protector)
        self.snapshot = migration.build_snapshot(raw())
        self.verify = MagicMock()

    def initialize(self, snapshot=None):
        return migration.initialize(self.repo, snapshot or self.snapshot, self.verify)

    def test_parser_preserves_ids_dates_absence_and_password_whitespace(self):
        item = source(last_check='2026-12-11T10:00:00', details={'disks': []})
        snapshot = migration.build_snapshot(raw(item))
        self.assertEqual(snapshot.records[0].catalog, fixtures.catalog())
        self.assertEqual(snapshot.records[0].declarations['last_check'], item['last_check'])
        self.assertEqual(snapshot.records[0].credentials.password, ' PRIVATE_PASSWORD ')
        self.assertNotIn('coletado_em', snapshot.records[0].declarations)
        self.assertNotIn('PRIVATE', repr(snapshot) + json.dumps(snapshot.summary()))

    def test_empty_or_unknown_fields_or_nested_secret_are_rejected_without_sql(self):
        invalid = (b'[]', b'{}', raw(source(extra=True)), raw(source(details={'password': 'PRIVATE'})),
                   raw(source(username=None)), raw(source(password='')), raw(source(password='\x00')),
                   raw(source(regional='REG_OTHER')), raw(source(regional='RG_RIO_DE_JANEIRO')),
                   raw(source(last_check='no-date')), raw(source(memory=float('nan'))))
        for content in invalid:
            with self.subTest(content_length=len(content)), self.assertRaises(Exception):
                migration.build_snapshot(content)
        self.factory.assert_not_called()

    def test_duplicate_json_keys_ids_and_canonical_ips_are_not_merged(self):
        for content in (b'[{"id":"one","id":"two"}]', raw(source(), source()),
                        raw(source(), source(id='second'))):
            with self.assertRaises(Exception):
                migration.build_snapshot(content)

    def test_empty_source_requires_explicit_opt_in_and_must_be_valid_json(self):
        snapshot = migration.build_snapshot(b'[]', allow_empty=True)
        self.assertEqual(snapshot.records, ())
        self.assertEqual(snapshot.summary()['vms'], 0)
        for content in (b'', b'{}', b'null', b'not json'):
            with self.subTest(content=content), self.assertRaises(VMRepositoryError):
                migration.build_snapshot(content, allow_empty=True)
        with self.assertRaises(VMRepositoryError):
            migration.initialize(self.repo, snapshot, self.verify)
        self.factory.assert_not_called()

    def rollback_database(self):
        before = deepcopy((self.db.rows, self.db.declarations, self.db.access, self.db.marker, self.db.activation))
        def restore():
            self.db.rows, self.db.declarations, self.db.access, self.db.marker, self.db.activation = deepcopy(before)
        self.db.autocommit = False
        self.db.rollback = MagicMock(side_effect=restore)
        self.db.close = MagicMock()
        self.db.commit = MagicMock(side_effect=AssertionError('Commit forbidden'))
        return migration.build_snapshot(b'[]', allow_empty=True)

    def test_diagnostic_exercises_marker_then_rolls_back_without_entering_connection(self):
        snapshot = self.rollback_database()
        with patch.object(Database, '__enter__', side_effect=AssertionError('Committing context forbidden')), \
                patch.object(VMRepository, '_codec', side_effect=AssertionError('No key required')):
            report = migration.diagnose_empty(snapshot, self.verify, connection_factory=self.factory)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_executado'])
        self.assertIsNone(self.db.marker)
        self.db.commit.assert_not_called()
        self.db.rollback.assert_called_once()
        self.db.close.assert_called_once()
        mutations = [sql for sql, _ in self.db.queries if sql.startswith(('INSERT', 'UPDATE', 'DELETE'))]
        self.assertEqual(len(mutations), 1)
        self.assertTrue(mutations[0].startswith('INSERT INTO operacional.vm_runtime_ativacao'))

    def test_diagnostic_refuses_nonempty_source_before_connecting(self):
        with self.assertRaises(VMRepositoryError):
            migration.diagnose_empty(self.snapshot, self.verify, connection_factory=self.factory)
        self.factory.assert_not_called()

    def test_diagnostic_rejects_autocommit_before_sql_and_closes_connection(self):
        snapshot = self.rollback_database()
        self.db.autocommit = True
        with self.assertRaises(VMRepositoryError):
            migration.diagnose_empty(snapshot, self.verify, connection_factory=self.factory)
        self.assertEqual(self.db.queries, [])
        self.db.close.assert_called_once()
        self.db.commit.assert_not_called()

    def test_diagnostic_preserves_existing_destination_and_never_repairs_it(self):
        self.db.marker = (1, self.snapshot.digest)
        snapshot = self.rollback_database()
        with self.assertRaises(VMRepositoryError):
            migration.diagnose_empty(snapshot, self.verify, connection_factory=self.factory)
        self.assertEqual(self.db.marker, (1, self.snapshot.digest))
        self.assertFalse(any(sql.startswith(('INSERT', 'UPDATE', 'DELETE')) for sql, _ in self.db.queries))
        self.db.close.assert_called_once()

    def test_diagnostic_rolls_back_on_source_change_or_sql_error(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                snapshot = self.rollback_database()
                self.db.fail_marker = not changed
                self.verify.side_effect = [None, None, VMRepositoryError('conflito')] if changed else None
                with self.assertRaises(VMRepositoryError):
                    migration.diagnose_empty(snapshot, self.verify, connection_factory=self.factory)
                self.assertIsNone(self.db.marker)
                self.db.rollback.assert_called_once()
                self.db.close.assert_called_once()

    def test_diagnostic_cannot_confirm_when_rollback_fails(self):
        snapshot = self.rollback_database()
        self.db.rollback.side_effect = OSError('PRIVATE rollback failure')
        with self.assertRaises(VMRepositoryError):
            migration.diagnose_empty(snapshot, self.verify, connection_factory=self.factory)
        self.db.close.assert_called_once()
        self.db.commit.assert_not_called()

    def test_failure_details_preserve_only_stage_code_and_valid_sqlstate(self):
        original = PermissionError('PRIVATE user password SQL values')
        original.sqlstate = '42501'
        cursor = MagicMock()
        cursor.execute.side_effect = original
        try:
            migration._execute_initialization(cursor, 'gravar_marcador', 'PRIVATE SQL', ('PRIVATE',))
        except VMRepositoryError as exc:
            report = migration.failure_details(exc, 'inicializacao_sql')
        self.assertEqual(report, {'etapa': 'gravar_marcador', 'codigo': 'indisponivel', 'sqlstate': '42501'})
        self.assertNotIn('PRIVATE', json.dumps(report))
        original.sqlstate = 'PRIVATE'
        self.assertIsNone(migration.failure_details(original, 'inicializacao_sql')['sqlstate'])

    def test_empty_initialization_only_inserts_marker_without_parent_or_key(self):
        snapshot = migration.build_snapshot(b'[]', allow_empty=True)
        with patch.object(self.repo, '_regional', side_effect=AssertionError('No inferred parent')), \
                patch.object(self.repo, '_codec', side_effect=AssertionError('No key needed')):
            migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
            report = migration.inspect(self.repo, check_credentials=True)
        self.assertEqual(report['vms_confirmadas'], 0)
        self.assertEqual(report['credenciais_decifradas_nesta_conta'], 0)
        self.assertEqual(self.verify.call_count, 3)
        self.assertEqual(self.db.marker, (1, snapshot.digest))
        mutations = [sql for sql, _ in self.db.queries if sql.startswith(('INSERT', 'UPDATE', 'DELETE'))]
        self.assertEqual(len(mutations), 1)
        self.assertTrue(mutations[0].startswith('INSERT INTO operacional.vm_runtime_ativacao'))

    def test_empty_initialization_cannot_overwrite_existing_or_partial_destination(self):
        snapshot = migration.build_snapshot(b'[]', allow_empty=True)
        self.db.access['orphan'] = ('synthetic', b'opaque')
        with self.assertRaises(VMRepositoryError):
            migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
        self.assertIsNone(self.db.marker)
        self.db.access.clear()
        migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
        with self.assertRaises(VMRepositoryError):
            migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
        self.assertEqual(self.db.marker, (1, snapshot.digest))

    def test_empty_initialization_commit_failure_and_changed_source_do_not_confirm(self):
        snapshot = migration.build_snapshot(b'[]', allow_empty=True)
        self.db.commit_failure = True
        with self.assertRaises(VMRepositoryError):
            migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
        self.assertIsNone(self.db.marker)
        self.db.commit_failure = False
        self.verify.side_effect = [None, VMRepositoryError('conflito')]
        with self.assertRaises(VMRepositoryError):
            migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
        self.assertIsNone(self.db.marker)

    def test_future_create_works_after_empty_activation_without_restoring_json(self):
        snapshot = migration.build_snapshot(b'[]', allow_empty=True)
        migration.initialize(self.repo, snapshot, self.verify, allow_empty=True)
        active = VMRepository(connection_factory=self.factory, protector=self.protector,
                              require_activation=True)
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Legacy source forbidden')):
            self.assertEqual(active.list(), [])
            record = active.create(fixtures.catalog(id='vm-new'), fixtures.CODE)
            self.assertEqual(active.get(record.catalog['id']).catalog['id'], 'vm-new')

    def test_password_values_are_not_part_of_public_confirmation_digest(self):
        other = migration.build_snapshot(raw(source(password='DIFFERENT_PRIVATE_PASSWORD')))
        self.assertEqual(other.digest, self.snapshot.digest)
        self.assertNotEqual(other.source_hash, self.snapshot.source_hash)

    def test_nonsecret_catalog_or_declaration_change_changes_public_digest(self):
        self.assertNotEqual(migration.build_snapshot(raw(source(name='Revised'))).digest, self.snapshot.digest)
        self.assertNotEqual(migration.build_snapshot(raw(source(status='Unreachable'))).digest, self.snapshot.digest)

    def test_one_transaction_includes_all_records_declarations_access_and_marker(self):
        snapshot = migration.build_snapshot(raw(source(), source(id='vm-second', ip='192.0.2.2')))
        result = self.initialize(snapshot)
        self.factory.assert_called_once_with(read_only=False)
        self.assertEqual(result['vms'], 2)
        self.assertEqual(self.db.marker, (1, snapshot.digest))
        self.assertEqual(len(self.db.rows), 2)
        self.assertEqual(len(self.db.access), 2)
        self.assertEqual(len(self.db.declarations), 2)
        self.assertEqual(self.repo.credentials('vm-second').password, ' PRIVATE_PASSWORD ')
        self.assertNotIn('PRIVATE', repr(self.db.queries))
        self.assertEqual(self.verify.call_count, 3)
        mutations = [sql for sql, _ in self.db.queries if sql.startswith(('INSERT', 'UPDATE', 'DELETE'))]
        self.assertTrue(mutations[-1].startswith('INSERT INTO operacional.vm_runtime_ativacao'))

    def test_all_credentials_are_protected_before_connecting(self):
        snapshot = migration.build_snapshot(raw(source(), source(id='vm-second', ip='192.0.2.2')))
        original = self.repo._seal
        def seal(vm_id, credentials):
            if vm_id == 'vm-second':
                raise VMRepositoryError('credencial_indisponivel')
            return original(vm_id, credentials)
        with patch.object(self.repo, '_seal', side_effect=seal), self.assertRaises(VMRepositoryError):
            self.initialize(snapshot)
        self.factory.assert_not_called()
        self.assertEqual(self.db.rows, {})

    def test_marker_failure_rolls_back_everything(self):
        self.db.fail_marker = True
        with self.assertRaises(VMRepositoryError):
            self.initialize()
        self.assertEqual((self.db.rows, self.db.access, self.db.declarations, self.db.marker), ({}, {}, {}, None))

    def test_failed_commit_does_not_return_success_and_is_not_retried(self):
        self.db.commit_failure = True
        with self.assertRaises(VMRepositoryError):
            self.initialize()
        self.assertEqual((self.db.rows, self.db.access, self.db.marker), ({}, {}, None))
        self.factory.assert_called_once()

    def test_source_change_before_or_during_transaction_aborts_without_marker(self):
        for stage in (1, 2, 3):
            with self.subTest(stage=stage):
                self.verify.side_effect = [None] * (stage - 1) + [VMRepositoryError('conflito')]
                with self.assertRaises(VMRepositoryError):
                    self.initialize()
                self.assertEqual((self.db.rows, self.db.access, self.db.marker), ({}, {}, None))

    def test_actual_source_recheck_detects_change_even_only_in_password(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(raw())
            migration.verify_current(path, self.snapshot)
            path.write_bytes(raw(source(password='CHANGED')))
            with self.assertRaises(VMRepositoryError):
                migration.verify_current(path, self.snapshot)

    def test_second_apply_is_rejected_without_upsert_delete_or_replacing_blob(self):
        self.initialize()
        before = deepcopy((self.db.rows, self.db.access, self.db.declarations, self.db.marker))
        with self.assertRaises(VMRepositoryError):
            self.initialize()
        self.assertEqual((self.db.rows, self.db.access, self.db.declarations, self.db.marker), before)
        self.assertFalse(any(sql.startswith(('UPDATE', 'DELETE')) for sql, _ in self.db.queries))

    def test_partial_destination_without_marker_is_not_repaired_automatically(self):
        self.repo.create(fixtures.catalog(), fixtures.CODE)
        with self.assertRaises(VMRepositoryError):
            self.initialize()
        self.assertIsNone(self.db.marker)

    def test_competing_initializer_or_missing_active_parent_blocks_load(self):
        self.db.lock_available = False
        with self.assertRaises(VMRepositoryError):
            self.initialize()
        self.db.lock_available = True
        self.db.parents[fixtures.CODE] = False
        with self.assertRaises(VMRepositoryError):
            self.initialize()
        self.assertEqual(self.db.rows, {})

    def test_audit_reads_sql_only_and_does_not_decrypt_by_default(self):
        self.initialize()
        self.db.queries.clear()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Local file forbidden')), \
                patch.object(self.repo, '_codec', side_effect=AssertionError('Decrypt forbidden')):
            report = migration.inspect(self.repo)
        self.assertEqual(report['vms_confirmadas'], 1)
        self.assertEqual(report['credenciais_decifradas_nesta_conta'], 0)
        self.assertFalse(any(sql.startswith(('INSERT', 'UPDATE', 'DELETE')) for sql, _ in self.db.queries))

    def test_explicit_access_audit_verifies_current_windows_profile_without_export(self):
        self.initialize()
        report = migration.inspect(self.repo, check_credentials=True)
        self.assertEqual(report['credenciais_decifradas_nesta_conta'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        wrong = VMRepository(connection_factory=self.factory, protector=fixtures.MemoryProtector())
        with self.assertRaises(VMRepositoryError):
            migration.inspect(wrong, check_credentials=True)

    def test_audit_requires_marker_but_allows_legitimate_empty_inventory_after_deletion(self):
        with self.assertRaises(VMRepositoryError):
            migration.inspect(self.repo)
        self.initialize()
        self.repo.delete('vm-original', expected_revision=1)
        self.assertEqual(migration.inspect(self.repo)['vms_confirmadas'], 0)

    def test_metadata_only_source_does_not_invent_access_or_observations(self):
        snapshot = migration.build_snapshot(raw(fixtures.catalog()))
        self.initialize(snapshot)
        self.assertEqual(self.db.declarations, {})
        self.assertEqual(self.db.access, {})
        self.assertEqual(self.repo.get('vm-original').native(), fixtures.catalog())

    def run_cli(self, args):
        with patch('sys.stdout', new_callable=io.StringIO) as stream, \
                patch.object(migration.vm_storage, 'enabled', return_value=False), \
                patch.object(migration, 'allowed_runtime', return_value=True), \
                patch.object(migration.repository, 'VMRepository', return_value=self.repo), \
                patch.object(migration, 'require_stopped_web') as stopped:
            result = migration.main(args)
        return result, json.loads(stream.getvalue()), stopped

    def test_default_cli_simulates_without_sql_dpapi_or_writes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(raw())
            code, report, stopped = self.run_cli(['--source', str(path)])
            self.assertEqual(path.read_bytes(), raw())
        self.assertEqual(code, 0)
        self.assertEqual(report['modo'], 'simulacao_sem_banco')
        self.assertFalse(report['postgresql_acessado'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.factory.assert_not_called()
        self.assertEqual(self.protector.values, {})
        stopped.assert_not_called()

    def test_cli_refuses_apply_without_all_explicit_confirmations_and_expected_digest(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(raw())
            for flags in ([], ['--writers-stopped'], ['--runtime-account-confirmed'],
                          ['--writers-stopped', '--runtime-account-confirmed', '--expected-digest', 'wrong']):
                code, report, _ = self.run_cli(['--source', str(path), '--apply', *flags])
                self.assertEqual(code, 1)
                self.assertNotIn('PRIVATE', json.dumps(report))
        self.factory.assert_not_called()

    def test_cli_diagnostic_uses_rollback_without_stopping_web_or_changing_flags(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(b'[]')
            with patch.object(migration, 'diagnose_empty', return_value={
                    'rollback_confirmado': True, 'commit_executado': False}) as diagnostic:
                code, report, stopped = self.run_cli(['--source', str(path), '--diagnose-empty'])
        self.assertEqual(code, 0)
        self.assertEqual(report['modo'], 'ensaio_sql_vazio_revertido')
        self.assertFalse(report['configuracao_alterada'])
        self.assertTrue(report['rollback_confirmado'])
        diagnostic.assert_called_once()
        stopped.assert_not_called()
        self.factory.assert_not_called()

    def test_cli_error_before_sql_does_not_claim_uncertain_commit(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(b'[]')
            code, report, _ = self.run_cli(['--source', str(path), '--initialize-empty', '--apply'])
        self.assertEqual(code, 1)
        self.assertEqual(report['etapa'], 'validacao_confirmacoes')
        self.assertFalse(report['resultado_de_commit_incerto_possivel'])

    def test_cli_empty_simulation_and_apply_require_explicit_empty_source(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(b'[]')
            code, report, stopped = self.run_cli(['--source', str(path), '--initialize-empty'])
            self.assertEqual(code, 0)
            self.assertEqual(report['vms'], 0)
            self.factory.assert_not_called()
            stopped.assert_not_called()
            for flags in ([], ['--writers-stopped', '--runtime-account-confirmed'],
                          ['--writers-stopped', '--runtime-account-confirmed', '--expected-digest', 'wrong']):
                code, _, _ = self.run_cli(['--source', str(path), '--initialize-empty', '--apply', *flags])
                self.assertEqual(code, 1)
            self.factory.assert_not_called()
            code, report, stopped = self.run_cli([
                '--source', str(path), '--initialize-empty', '--apply', '--writers-stopped',
                '--runtime-account-confirmed', '--expected-digest', report['digest_carga']])
            self.assertEqual(code, 0)
            self.assertEqual(report['modo'], 'inicializacao_sql_vazia_confirmada')
            self.assertFalse(report['configuracao_alterada'])
            stopped.assert_called_once()

    def test_cli_empty_mode_refuses_nonempty_source_and_database_inspection(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(raw())
            code, _, stopped = self.run_cli(['--source', str(path), '--initialize-empty'])
        self.assertEqual(code, 1)
        stopped.assert_not_called()
        self.assertEqual(self.run_cli(['--initialize-empty', '--check-database'])[0], 1)
        self.factory.assert_not_called()

    def test_cli_success_only_after_full_commit_and_does_not_change_backend(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.json'
            path.write_bytes(raw())
            code, report, stopped = self.run_cli(['--source', str(path), '--apply', '--writers-stopped',
                '--runtime-account-confirmed', '--expected-digest', self.snapshot.digest])
        self.assertEqual(code, 0)
        self.assertEqual(report['modo'], 'carga_sql_primaria_confirmada')
        self.assertFalse(report['configuracao_alterada'])
        stopped.assert_called_once()

    def test_check_database_cli_does_not_read_json_even_after_retirement(self):
        self.initialize()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Local file forbidden')):
            code, report, _ = self.run_cli(['--check-database', '--check-credentials'])
        self.assertEqual(code, 0)
        self.assertEqual(report['credenciais_decifradas_nesta_conta'], 1)

    def test_active_or_unverifiable_listener_is_not_assumed_stopped(self):
        for status in (0, 10060, 10065):
            probe = MagicMock()
            probe.__enter__.return_value.connect_ex.return_value = status
            with patch.object(migration.sys, 'platform', 'linux'), \
                    patch.object(migration.socket, 'socket', return_value=probe), self.assertRaises(VMRepositoryError):
                migration.require_stopped_web()
        for status in (migration.errno.ECONNREFUSED, 10061):
            probe = MagicMock()
            probe.__enter__.return_value.connect_ex.return_value = status
            with patch.object(migration.sys, 'platform', 'linux'), \
                    patch.object(migration.socket, 'socket', return_value=probe):
                migration.require_stopped_web()

    def test_windows_stopped_check_requires_verified_empty_inventory(self):
        result = MagicMock(returncode=0, stdout='{"listeners":0,"processes":0}')
        with patch.object(migration.sys, 'platform', 'win32'), \
                patch.object(migration.subprocess, 'run', return_value=result) as run, \
                patch.object(migration.socket, 'socket', side_effect=AssertionError('No TCP inference')):
            migration.require_stopped_web()
        self.assertEqual(run.call_args.kwargs['timeout'], 20)
        self.assertEqual(run.call_args.kwargs['env']['SENTINEL_VM_CUTOVER_ROOT'], str(migration.ROOT))
        self.assertIn('Get-NetTCPConnection -State Listen -ErrorAction Stop', run.call_args.args[0][-1])
        self.assertIn('Get-CimInstance Win32_Process -ErrorAction Stop', run.call_args.args[0][-1])

    def test_windows_listener_or_monitor_blocks_before_sql(self):
        for state, reason in (({'listeners': 1, 'processes': 0}, 'listener_ativo'),
                              ({'listeners': 0, 'processes': 1}, 'processo_web_ou_monitor_ativo')):
            with self.subTest(reason=reason), patch.object(migration.sys, 'platform', 'win32'), \
                    patch.object(migration.subprocess, 'run', return_value=MagicMock(
                        returncode=0, stdout=json.dumps(state))), self.assertRaises(VMRepositoryError) as raised:
                migration.require_stopped_web()
            self.assertEqual(migration.failure_details(raised.exception, 'verificacao_web_parada')
                             ['diagnostico_web'], reason)

    def test_windows_inventory_failure_is_closed_and_does_not_export_output(self):
        for output in ('private detail', '{}', 'null', '{"listeners":false,"processes":0}',
                       '{"listeners":-1,"processes":0}', '{"listeners":0,"processes":0,"extra":1}'):
            with self.subTest(output=output), patch.object(migration.sys, 'platform', 'win32'), \
                    patch.object(migration.subprocess, 'run', return_value=MagicMock(
                        returncode=0, stdout=output)), self.assertRaises(VMRepositoryError) as raised:
                migration.require_stopped_web()
            report = migration.failure_details(raised.exception, 'verificacao_web_parada')
            self.assertEqual(report['diagnostico_web'], 'consulta_windows_inconclusiva')
            self.assertNotIn('private', json.dumps(report))
        for result in (MagicMock(returncode=1, stdout='{"listeners":0,"processes":0}'), None):
            with patch.object(migration.sys, 'platform', 'win32'), \
                    patch.object(migration.subprocess, 'run', return_value=result,
                                 side_effect=TimeoutError() if result is None else None), \
                    self.assertRaises(VMRepositoryError):
                migration.require_stopped_web()

    def test_cli_database_modes_require_rigel_production(self):
        with patch.object(migration, 'allowed_runtime', return_value=False), \
                patch.object(migration.repository, 'VMRepository') as factory, \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('Source forbidden')), \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(migration.main(['--check-database']), 1)
            self.assertEqual(migration.main(['--apply']), 1)
        factory.assert_not_called()

    def test_selected_sql_backend_refuses_source_import(self):
        with patch.object(migration.vm_storage, 'enabled', return_value=True), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('Source forbidden')), \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(migration.main([]), 1)
        self.factory.assert_not_called()

    def test_sql_marker_is_insert_only_for_initialization_not_updatable_by_collector(self):
        sql = (migration.ROOT / 'scripts/database/sql/037_vm_runtime_activation.sql').read_text()
        self.assertIn('GRANT SELECT, INSERT ON operacional.vm_runtime_ativacao TO sentinel_collector', sql)
        self.assertNotIn('GRANT UPDATE', sql)
        self.assertNotIn('GRANT DELETE', sql)


if __name__ == '__main__':
    unittest.main()
