from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_server_observation as migration
from tests.unit.server_observation_repository_test import Model, Cursor, payload

DATABASE = 'sentinel_server_observation_rehearsal_20261216_100000_001'


class Connection:
    autocommit = False

    def __init__(self, model):
        self.model = model
        self.rollback = Mock()
        self.close = Mock()

    def cursor(self):
        return Cursor(self.model, False)


class ServerObservationMigrationTest(unittest.TestCase):
    def directory(self):
        temporary = tempfile.TemporaryDirectory(dir=migration.ROOT)
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def bundle(self):
        path = self.directory() / 'bundle.json'
        path.write_text(json.dumps(payload()), encoding='utf-8')
        return path

    def test_freeze_preserves_raw_fields_and_files_and_never_overwrites(self):
        directory = self.directory()
        originals = {}
        for name, observation in payload().items():
            raw = json.dumps(observation).encode()
            (directory / name).write_bytes(raw)
            originals[name] = raw
        destination = directory / 'bundle.json'
        report = migration.freeze(directory, destination)
        self.assertEqual(migration.read_bundle(destination), payload())
        self.assertEqual(report['arquivos_observacao'], 2)
        for name, raw in originals.items():
            self.assertEqual((directory / name).read_bytes(), raw)
        with self.assertRaises(FileExistsError):
            migration.freeze(directory, destination)
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_freeze_refuses_mutating_or_invalid_sources_before_creating_output(self):
        directory = self.directory()
        name, observation = next(iter(payload().items()))
        raw = json.dumps(observation).encode()
        (directory / name).write_bytes(raw)
        destination = directory / 'bundle.json'
        with patch.object(migration.source, '_read', side_effect=[raw, b'changed']):
            with self.assertRaises(ValueError):
                migration.freeze(directory, destination)
        self.assertFalse(destination.exists())
        (directory / name).write_bytes(b'{"tentativa_em":NaN}')
        with self.assertRaises(ValueError):
            migration.freeze(directory, destination)
        self.assertFalse(destination.exists())

    def test_rehearsal_uses_real_repository_and_rolls_back_all_connections(self):
        model, connections = Model(), []
        model.identity = (DATABASE, 'sentinel_collector', 5433)
        def factory(**kwargs):
            connection = Connection(model)
            connections.append(connection)
            return connection
        repo = migration.rehearsal_repository(DATABASE, connection_factory=factory)
        bundle = self.bundle()
        digest = migration.source.simulate(payload(), now=migration.datetime.now(migration.timezone.utc))['digest_carga']
        with patch.object(migration, 'fingerprint', return_value=b'unchanged'):
            report = migration.rehearse(repo, bundle, digest)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_executado'])
        self.assertTrue(report['cadastro_e_espelho_anteriores_preservados'])
        self.assertIsNone(model.row)
        self.assertTrue(any('INSERT INTO operacional.server_observation_runtime' in sql for sql in model.sql))
        for connection in connections:
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()

    def test_rehearsal_refuses_wrong_target_autocommit_or_identity_and_still_closes(self):
        for database in ('sentinel', 'postgres', DATABASE + ';DROP', DATABASE + '_extra'):
            with self.assertRaises(migration.repository.ServerObservationError):
                migration.rehearsal_repository(database)
        for autocommit, database in ((True, DATABASE), (False, 'sentinel')):
            model = Model()
            model.identity = (database, 'sentinel_collector', 5433)
            connection = Connection(model)
            connection.autocommit = autocommit
            repo = migration.rehearsal_repository(DATABASE, connection_factory=lambda **kw: connection)
            with self.assertRaises(migration.repository.ServerObservationError):
                repo.read()
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            self.assertIsNone(model.row)

    def test_digest_mismatch_precedes_database_access_and_previous_authority_blocks(self):
        path = self.bundle()
        repo = Mock()
        with self.assertRaises(migration.repository.ServerObservationError):
            migration.rehearse(repo, path, '0' * 64)
        repo.read.assert_not_called()
        with self.assertRaises(migration.repository.ServerObservationError):
            migration.require_empty(repo)

    def test_legacy_fingerprint_change_blocks_success(self):
        # Exercise the full orchestration with a real rollback repository.
        model = Model()
        model.identity = (DATABASE, 'sentinel_collector', 5433)
        repo = migration.rehearsal_repository(DATABASE, connection_factory=lambda **kw: Connection(model))
        path = self.bundle()
        digest = migration.source.simulate(payload(), now=migration.datetime.now(migration.timezone.utc))['digest_carga']
        with patch.object(migration, 'fingerprint', side_effect=[b'before', b'after']):
            with self.assertRaises(migration.repository.ServerObservationError):
                migration.rehearse(repo, path, digest)
        self.assertIsNone(model.row)

    def test_cli_requires_explicit_apply_context_and_sanitizes_failures_without_claiming_success(self):
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), redirect_stdout(io.StringIO()), \
                patch.object(migration.repository, 'ServerObservationRepository') as repo:
            self.assertEqual(migration.main(['--apply']), 1)
            repo.assert_not_called()
        out = io.StringIO()
        with patch.dict('os.environ', {'COMPUTERNAME': 'OTHER'}), redirect_stdout(out):
            self.assertEqual(migration.main(['--rehearse-db', DATABASE]), 1)
        report = json.loads(out.getvalue())
        self.assertFalse(report['commit_executado'])
        self.assertNotIn('PRIVATE', out.getvalue())
