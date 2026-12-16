from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_server_observation as migration
from scripts.database import audit_server_observation as audit
from services import server_observation_repository as repository
from tests.unit.server_observation_repository_test import Model, TARGET, sample, payload


class ServerObservationActivationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=migration.ROOT)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.native = self.root / 'native'
        self.native.mkdir()
        self.bundle = self.root / 'bundle.json'
        self.bundle.write_text(json.dumps(payload()), encoding='utf-8')
        for name, value in payload().items():
            (self.native / name).write_text(json.dumps(value), encoding='utf-8')
        p = patch.object(migration.source, 'SOURCE_PATH', self.native)
        p.start()
        self.addCleanup(p.stop)
        self.db = Model()
        self.repo = repository.ServerObservationRepository(connection_factory=self.db.connection)
        self.digest = migration.source.simulate(payload(), now=datetime.now(timezone.utc))['digest_carga']

    def apply(self):
        with patch('services.server_observation_storage.enabled', return_value=False), \
                patch('scripts.database.migrate_vm_runtime.require_stopped_web') as stopped:
            result = migration.apply(self.repo, self.bundle, self.digest)
            self.assertGreaterEqual(stopped.call_count, 2)
            return result

    def test_load_commits_once_then_read_only_source_and_projection_checks_confirm_it(self):
        report = self.apply()
        self.assertTrue(report['commit_executado'])
        self.assertEqual(report['modo'], 'carga_sql_confirmada')
        checked = migration.inspect_database(self.repo, expected=payload())
        self.assertTrue(checked['conteudo_integral_confere_com_origem'])
        self.assertTrue(checked['projecao_normalizada_conferida'])
        self.assertEqual(checked['alvos_sem_observacao'], 0)
        self.assertTrue(all(self.db.calls[-2:]))
        before = deepcopy((self.db.row, self.db.projection))
        with self.assertRaises(repository.ServerObservationError):
            self.apply()
        self.assertEqual((self.db.row, self.db.projection), before)

    def test_mismatched_digest_source_or_running_web_blocks_without_a_commit(self):
        with patch('services.server_observation_storage.enabled', return_value=False), \
                patch('scripts.database.migrate_vm_runtime.require_stopped_web', side_effect=RuntimeError('PRIVATE')):
            with self.assertRaises(RuntimeError):
                migration.apply(self.repo, self.bundle, self.digest)
        self.assertIsNone(self.db.row)
        name = next(iter(payload()))
        (self.native / name).write_text('{}', encoding='utf-8')
        with self.assertRaises(repository.ServerObservationError):
            self.apply()
        self.assertIsNone(self.db.row)

    def test_read_only_check_rejects_divergent_projection_or_source_without_exporting_values(self):
        self.apply()
        with self.assertRaises(repository.ServerObservationError):
            migration.inspect_database(self.repo, expected={})
        self.db.projection[0] = (*self.db.projection[0][:-1], False)
        with self.assertRaises(repository.ServerObservationError):
            migration.inspect_database(self.repo)

    def test_native_verification_accepts_partial_retirement_and_preserves_controls(self):
        retired = self.root / 'retired'
        retired.mkdir()
        (self.native / '_monitor_status.json').write_text('PRIVATE_CONTROL', encoding='utf-8')
        names = list(payload())
        (self.native / names[0]).replace(retired / names[0])
        report = migration.verify_native(payload(), retired)
        self.assertEqual(report['arquivos_nativos_presentes'], 1)
        self.assertEqual(report['arquivos_retirados_confirmados'], 1)
        (self.native / names[1]).replace(retired / names[1])
        self.assertEqual(migration.verify_native(payload(), retired)['arquivos_nativos_presentes'], 0)
        self.assertEqual((self.native / '_monitor_status.json').read_text(), 'PRIVATE_CONTROL')
        self.assertNotIn(names[0], json.dumps(report))

    def test_duplicate_missing_changed_or_redirected_native_files_fail_closed(self):
        retired = self.root / 'retired'
        retired.mkdir()
        name = next(iter(payload()))
        (retired / name).write_text(json.dumps(payload()[name]), encoding='utf-8')
        with self.assertRaises(repository.ServerObservationError):
            migration.verify_native(payload(), retired)
        (retired / name).unlink()
        (self.native / name).unlink()
        with self.assertRaises(repository.ServerObservationError):
            migration.verify_native(payload(), retired)

    def test_default_simulation_does_not_open_database_and_apply_requires_guarded_backup_path(self):
        with redirect_stdout(io.StringIO()), patch.object(repository, 'ServerObservationRepository') as repo:
            self.assertEqual(migration.main(['--source', str(self.bundle)]), 0)
            repo.assert_not_called()
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                redirect_stdout(io.StringIO()), patch.object(repository, 'ServerObservationRepository') as repo:
            self.assertEqual(migration.main(['--apply', '--source', str(self.bundle), '--expected-digest', self.digest,
                '--writers-stopped', '--runtime-account-confirmed']), 1)
            repo.assert_not_called()

    def test_audit_is_config_only_by_default_and_checks_real_consistency_only_when_explicit(self):
        self.apply()
        with patch.object(audit.storage, 'enabled', return_value=True), \
                patch.object(audit, 'ServerObservationRepository', return_value=self.repo) as factory:
            report = audit.inspect_primary()
            factory.assert_not_called()
            self.assertFalse(report['estado_sql_confirmado'])
            report = audit.inspect_primary(check_database=True)
            self.assertTrue(report['estado_sql_confirmado'])
            self.assertFalse(report['fallback_local_permitido'])
            self.assertNotIn('PRIVATE', json.dumps(report))
            self.assertFalse(report['credenciais_servidores_acessadas'])

    def test_consolidated_audit_requires_explicit_sql_and_does_not_reuse_optional_reader_status(self):
        from scripts.database import audit_readers
        with patch.object(audit.storage, 'enabled', return_value=True), \
                patch.object(audit_readers, 'import_module', return_value=Mock()), \
                patch.object(audit, 'ServerObservationRepository') as repo:
            report = audit_readers.inspect_reader('conectividade_servidores', 'server_connectivity_reader')
            self.assertFalse(report['prontidao_confirmada'])
            self.assertFalse(report['fallback_local_permitido'])
            self.assertTrue(report['leitura_direta_por_requisicao_ou_lote'])
            repo.assert_not_called()
        with patch.object(audit_readers, 'inspect_reader', side_effect=lambda *args: {'prontidao_confirmada': True}), \
                patch.object(audit, 'inspect_primary', return_value={'estado_sql_confirmado': True,
                     'postgresql_acessado': True}) as check:
            report = audit_readers.audit_readers(check_server_observation=True)
            self.assertTrue(report['todos_dominios_conferidos'])
            self.assertTrue(report['postgresql_acessado'])
            check.assert_called_once_with(check_database=True)
