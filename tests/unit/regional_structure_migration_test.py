"""Regional load/rehearsal contracts. Synthetic data, no DB, vault or process probing."""

from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import migrate_regional_structure as cli
from services import regional_structure_repository as repository
from tests.unit.regional_structure_repository_test import sample
from tests.unit.regional_structure_atomic_projection_test import AtomicModel, AtomicCursor

DATABASE = 'sentinel_regional_rehearsal_20261214_123456_789'


class RehearsalCursor(AtomicCursor):
    def execute(self, sql, params=None):
        if sql == 'SELECT current_database(),current_user,inet_server_port()':
            self.result = (DATABASE, 'sentinel_collector', 5433)
        else:
            super().execute(sql, params)


class RawConnection:
    autocommit = False

    def __init__(self):
        self.model = AtomicModel()
        self.active_cursor = RehearsalCursor(deepcopy(self.model.state), self.model.calls)
        self.rollbacks, self.closed = 0, False

    def cursor(self):
        return self.active_cursor

    def commit(self):
        raise AssertionError('Rehearsal must never commit')

    def rollback(self):
        self.rollbacks += 1
        self.active_cursor.state = deepcopy(self.model.state)

    def close(self):
        self.closed = True


class RegionalStructureMigrationTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.source = Path(self.directory.name) / 'source.json'
        self.source.write_text(json.dumps(sample()), encoding='utf-8')
        self.snapshot = cli.build_snapshot(self.source.read_bytes())
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for context in (patch.object(cli.storage, 'enabled', return_value=False),
                        patch.object(cli.storage, 'SOURCE_PATH', self.source),
                        patch.object(cli, 'allowed_runtime', return_value=True)):
            self.stack.enter_context(context)

    def run_cli(self, *args):
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            status = cli.main(list(args))
        return status, json.loads(output.getvalue())

    def test_default_simulation_has_no_sql_vault_or_configuration_writes(self):
        original = self.source.read_bytes()
        with patch.object(repository, 'RegionalStructureRepository') as repo, \
                patch.object(cli, 'allowed_runtime', return_value=False), \
                patch('core.secret_store.JsonSecretStore') as store:
            status, report = self.run_cli('--source', str(self.source))
        self.assertEqual(status, 0)
        self.assertEqual(report['modo'], 'simulacao_sem_banco')
        self.assertEqual((report['regionais'], report['servidores'], report['referencias_cofre']), (1, 1, 1))
        repo.assert_not_called()
        store.assert_not_called()
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(list(self.source.parent.iterdir()), [self.source])
        for forbidden in ('192.0.2.1', 'Synthetic server', 'credential_ref', 'regionals/test'):
            self.assertNotIn(forbidden, json.dumps(report))

    def test_duplicate_keys_plaintext_and_invalid_native_data_fail_before_sql(self):
        plaintext = sample()
        plaintext['regionais']['REG_TESTE']['servidores'][0]['senha'] = 'PRIVATE_PASSWORD'
        invalid = sample()
        invalid['regionais']['REG_TESTE']['servidores'][0]['ip'] = 'invalid'
        for raw in (b'{"regionais":{},"regionais":{}}', json.dumps(plaintext).encode(),
                    json.dumps(invalid).encode(), b'[]',
                    json.dumps({'regionais': {}, 'configuracao': sample()['configuracao']}).encode()):
            self.source.write_bytes(raw)
            with patch.object(repository, 'RegionalStructureRepository') as repo:
                status, report = self.run_cli('--source', str(self.source))
            self.assertEqual(status, 1)
            self.assertNotIn('PRIVATE_PASSWORD', json.dumps(report))
            repo.assert_not_called()

    def test_digest_preserves_declared_fields_and_reference_values_without_resolving(self):
        source = sample()
        result = cli.build_snapshot(json.dumps(source).encode())
        self.assertEqual(result.payload, source)
        source['regionais'].clear()
        self.assertTrue(result.payload['regionais'])
        self.assertNotIn('192.0.2.1', repr(result))
        self.assertEqual(result.digest, self.snapshot.digest)

    def test_unknown_fields_are_preserved_but_not_published_in_digest(self):
        source = sample()
        source['legacy_extension'] = 'SYNTHETIC_PRIVATE_VALUE'
        first = cli.build_snapshot(json.dumps(source).encode())
        source['legacy_extension'] = 'OTHER_PRIVATE_VALUE'
        second = cli.build_snapshot(json.dumps(source).encode())
        self.assertNotEqual(first.payload, second.payload)
        self.assertNotEqual(first.source_hash, second.source_hash)
        self.assertEqual(first.digest, second.digest)
        self.assertNotIn('PRIVATE_VALUE', json.dumps(first.summary()))

    def test_source_byte_change_is_detected_even_when_payload_equivalent(self):
        self.source.write_bytes(self.source.read_bytes() + b'\n')
        with self.assertRaises(repository.RegionalStructureError):
            cli.verify_current(self.source, self.snapshot)

    def test_reference_readback_is_strict_and_never_writes_vault(self):
        store = MagicMock()
        reference = self.snapshot.references[0]
        for values in ({}, {reference: ''}, {reference: 'synthetic', 'other': 'value'}):
            store.get_many.return_value = values
            with self.assertRaises(repository.RegionalStructureError):
                cli.verify_references(self.snapshot, store=store)
        store.get_many.return_value = {reference: 'synthetic'}
        self.assertEqual(cli.verify_references(self.snapshot, store=store), 1)
        store.put_many.assert_not_called()
        store.put.assert_not_called()

    def test_wrong_context_digest_or_confirmations_prevent_sql_and_vault_access(self):
        cases = [('--apply', '--expected-digest', 'wrong'),
                 ('--apply', '--expected-digest', self.snapshot.digest),
                 ('--rehearse-db', DATABASE, '--expected-digest', 'wrong')]
        for args in cases:
            with patch.object(cli, 'verify_references') as verify, \
                    patch.object(repository, 'RegionalStructureRepository') as repo:
                status, report = self.run_cli('--source', str(self.source), *args)
            self.assertEqual(status, 1)
            self.assertFalse(report['resultado_de_commit_incerto_possivel'])
            verify.assert_not_called()
            repo.assert_not_called()
        with patch.object(cli, 'allowed_runtime', return_value=False), \
                patch.object(Path, 'read_bytes') as read:
            self.assertEqual(self.run_cli('--check-database')[0], 1)
        read.assert_not_called()

    def test_rehearsal_cannot_target_production_or_arbitrary_database(self):
        for database in ('sentinel', 'postgres', DATABASE + ';DROP', 'sentinel_regional_rehearsal_1'):
            with patch.object(cli, 'verify_references') as verify:
                self.assertEqual(self.run_cli('--rehearse-db', database)[0], 1)
            verify.assert_not_called()
            with self.assertRaises(repository.RegionalStructureError):
                cli.rehearsal_repository(database)

    def test_rehearsal_real_repository_always_rolls_back_and_closes(self):
        connection = RawConnection()
        factory = MagicMock(return_value=connection)
        repo = cli.rehearsal_repository(DATABASE, connection_factory=factory)
        result = repo.initialize(sample(), verify_source=lambda: cli.verify_current(self.source, self.snapshot))
        self.assertEqual(result.revision, 1)
        self.assertEqual(connection.rollbacks, 1)
        self.assertTrue(connection.closed)
        self.assertIsNone(connection.active_cursor.state['aggregate'])
        factory.assert_called_once_with(read_only=False)

    def test_source_failure_inside_initialization_reverts_normalized_catalog_and_authority(self):
        model = AtomicModel()
        repo = repository.RegionalStructureRepository(connection_factory=model.connection)

        def changed():
            self.source.write_bytes(b'changed')
            cli.verify_current(self.source, self.snapshot)

        with patch('services.operational_postgres._identity'), \
                self.assertRaises(repository.RegionalStructureError):
            repo.initialize(sample(), verify_source=changed)
        self.assertIsNone(model.state['aggregate'])
        self.assertEqual(model.state['regionals'], [])
        self.assertEqual(model.rollbacks, 1)

    def test_rehearsal_autocommit_wrong_identity_and_rollback_error_are_not_success(self):
        for failure in ('autocommit', 'identity', 'rollback'):
            connection = RawConnection()
            if failure == 'autocommit':
                connection.autocommit = True
            elif failure == 'identity':
                connection.active_cursor.fetchone = MagicMock(return_value=('sentinel', 'sentinel_collector', 5433))
            else:
                connection.rollback = MagicMock(side_effect=RuntimeError('PRIVATE'))
            repo = cli.rehearsal_repository(DATABASE, connection_factory=lambda **kwargs: connection)
            with self.subTest(failure=failure), self.assertRaises(repository.RegionalStructureError):
                repo.initialize(sample())
            self.assertTrue(connection.closed)

    def test_apply_requires_web_stop_and_revalidates_source_before_commit(self):
        repo = MagicMock()
        repo.initialize.return_value = repository.StructureSnapshot(1, sample())
        with patch('scripts.database.migrate_vm_runtime.require_stopped_web') as stopped, \
                patch.object(cli, 'verify_references') as verify, \
                patch.object(repository, 'RegionalStructureRepository', return_value=repo):
            status, report = self.run_cli('--apply', '--expected-digest', self.snapshot.digest,
                                           '--writers-stopped', '--runtime-account-confirmed')
        self.assertEqual(status, 0)
        self.assertEqual(report['modo'], 'carga_sql_confirmada')
        stopped.assert_called_once_with()
        verify.assert_called_once()
        callback = repo.initialize.call_args.kwargs['verify_source']
        self.source.write_bytes(b'changed')
        with self.assertRaises(repository.RegionalStructureError):
            callback()

    def test_apply_web_failure_does_not_connect_and_commit_failure_is_reported_uncertain(self):
        args = ('--apply', '--expected-digest', self.snapshot.digest,
                '--writers-stopped', '--runtime-account-confirmed')
        with patch('scripts.database.migrate_vm_runtime.require_stopped_web', side_effect=RuntimeError('PRIVATE')), \
                patch.object(repository, 'RegionalStructureRepository') as repo:
            status, report = self.run_cli(*args)
        self.assertEqual(status, 1)
        self.assertEqual(report['etapa'], 'verificacao_web_parada')
        self.assertFalse(report['resultado_de_commit_incerto_possivel'])
        repo.assert_not_called()
        with patch('scripts.database.migrate_vm_runtime.require_stopped_web'), \
                patch.object(cli, 'verify_references'), \
                patch.object(repository, 'RegionalStructureRepository') as repo:
            repo.return_value.initialize.side_effect = RuntimeError('PRIVATE')
            status, report = self.run_cli(*args)
        self.assertEqual(status, 1)
        self.assertTrue(report['resultado_de_commit_incerto_possivel'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_check_database_does_not_read_file_or_activate_backend(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No source')) as read, \
                patch.object(cli, 'inspect_database', return_value={'cadastro_sql_confere': True}) as inspect, \
                patch.object(repository, 'RegionalStructureRepository'):
            status, report = self.run_cli('--check-database')
        self.assertEqual(status, 0)
        self.assertTrue(report['cadastro_sql_confere'])
        inspect.assert_called_once()
        read.assert_not_called()

    def test_real_inspector_uses_one_sql_snapshot_and_checks_normalized_catalog(self):
        conn, cursor = MagicMock(), MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        source = repository._server_projection(sample())
        cursor.fetchone.side_effect = [(1, 1, sample()), (source.published_at, source.digest)]
        cursor.fetchall.side_effect = [[(*row, True) for row in source.regionals],
                                       [(*row, True) for row in source.servers], [], []]
        factory = MagicMock(return_value=conn)
        repo = repository.RegionalStructureRepository(connection_factory=factory)
        with patch('services.operational_postgres._identity'), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            report = cli.inspect_database(repo)
        self.assertTrue(report['cadastro_sql_confere'])
        self.assertFalse(report['cadastro_json_lido'])
        self.assertEqual(report['revisao'], 1)
        factory.assert_called_once_with(read_only=True)
        conn.cursor.assert_called_once_with()
        self.assertTrue(all(call.args[0].startswith(('SELECT ', 'SET '))
                            for call in cursor.execute.call_args_list))
        self.assertNotIn('192.0.2.1', json.dumps(report))

    def test_real_inspector_refuses_projection_mismatch_even_with_matching_marker(self):
        conn, cursor = MagicMock(), MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        source = repository._server_projection(sample())
        cursor.fetchone.side_effect = [(1, 1, sample()), (source.published_at, source.digest)]
        cursor.fetchall.side_effect = [[(*row, True) for row in source.regionals], []]
        repo = repository.RegionalStructureRepository(connection_factory=lambda **kwargs: conn)
        with patch('services.operational_postgres._identity'), self.assertRaises(repository.RegionalStructureError):
            cli.inspect_database(repo)

    def test_post_commit_inspector_accepts_realistic_sql_timezone_and_inet_results(self):
        from tests.unit.operational_link_postgres_audit_test import record
        from services.operational_link_postgres import _row_digest
        payload = sample()
        payload['regionais']['REG_TESTE']['links_internet_auto'] = [
            record(password={'credential_ref': 'synthetic/link/password'})]
        source = repository._server_projection(payload)
        links = repository._link_projection(payload, source.published_at)
        row = list(links.rows[0])
        offset = timezone(timedelta(hours=-3))
        row[9] += '/32'
        for index in (21, 22):
            row[index] = row[index].astimezone(offset)
        conn, cursor = MagicMock(), MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [(1, 1, payload), (source.published_at.astimezone(offset), source.digest)]
        cursor.fetchall.side_effect = [[(*item, True) for item in source.regionals],
                                       [(*item, True) for item in source.servers], [(*row, True)],
                                       [(*row[:2], row[22], _row_digest(links.rows[0]))]]
        repo = repository.RegionalStructureRepository(connection_factory=lambda **kwargs: conn)
        with patch('services.operational_postgres._identity'):
            result = cli.inspect_database(repo, expected_payload=payload)
        self.assertEqual(result['links_atuais_validados'], 1)
        self.assertTrue(result['conteudo_integral_confere_com_origem'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        conn.commit.assert_not_called()

    def test_resume_conference_compares_full_payload_not_just_public_digest(self):
        conn, cursor = MagicMock(), MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor
        expected = sample()
        modified = deepcopy(expected)
        modified['campo_raiz'] = ['changed unknown field']
        self.assertEqual(cli.build_snapshot(json.dumps(expected).encode()).digest,
                         cli.build_snapshot(json.dumps(modified).encode()).digest)
        cursor.fetchone.return_value = (1, 1, modified)
        repo = repository.RegionalStructureRepository(connection_factory=lambda **kwargs: conn)
        with patch('services.operational_postgres._identity'), self.assertRaises(repository.RegionalStructureError):
            cli.inspect_database(repo, expected_payload=expected)

    def test_verify_source_is_only_read_only_and_never_initializes(self):
        with patch.object(cli, 'inspect_database', return_value={'conteudo_integral_confere_com_origem': True}) as inspect, \
                patch.object(cli.storage, 'require_canonical_source'), \
                patch.object(repository, 'RegionalStructureRepository') as repo:
            status, report = self.run_cli('--check-database', '--verify-source', '--source', str(self.source))
        self.assertEqual(status, 0)
        self.assertTrue(report['conteudo_integral_confere_com_origem'])
        self.assertEqual(inspect.call_args.kwargs['expected_payload'], sample())
        repo.return_value.initialize.assert_not_called()
        self.assertEqual(self.run_cli('--verify-source')[0], 1)

    def test_safe_sqlstate_diagnostic_does_not_export_driver_message(self):
        class DriverFailure(Exception):
            sqlstate = '42501'

        try:
            try:
                raise DriverFailure('PRIVATE')
            except Exception:
                raise repository.RegionalStructureError() from None
        except Exception as error:
            report = cli.failure_details(error, 'inicializacao_sql', True)
        self.assertEqual(report['sqlstate'], '42501')
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_link_failure_code_survives_safe_repository_wrapping(self):
        from services.link_reader import LinkReadError
        try:
            try:
                raise LinkReadError('observacao_invalida')
            except Exception:
                raise repository.RegionalStructureError() from None
        except Exception as error:
            report = cli.failure_details(error, 'conferencia_sql', False)
        self.assertEqual(report['diagnostico_links'], 'observacao_invalida')

    def test_ddl_retains_production_guard_and_only_allows_named_rehearsal_database(self):
        sql = (cli.ROOT / 'scripts/database/sql/039_regional_structure_repository.sql').read_text()
        self.assertIn("current_database() <> 'sentinel'", sql)
        self.assertIn("'^sentinel_regional_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$'", sql)
        self.assertIn('5433', sql)
        self.assertIn('E:/Sentinel/PostgreSQL/data', sql)
        self.assertNotIn('GRANT DELETE', sql)


if __name__ == '__main__':
    unittest.main()
