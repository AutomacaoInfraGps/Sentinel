from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_vpn_observation as migration
from services import vpn_observation_repository as repository
from tests.unit.vpn_observation_source_test import group, state, encode, NOW

ROOT = Path(__file__).resolve().parents[2]
DATABASE = 'sentinel_vpn_observation_rehearsal_20261216_100000_001'


class VPNObservationMigrationTest(unittest.TestCase):
    def test_freeze_selects_only_group_and_never_overwrites(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            live = Path(directory) / 'live.json'
            frozen = Path(directory) / 'frozen.json'
            live.write_bytes(encode(state()))
            original = live.read_bytes()
            with patch.object(migration.source, 'SOURCE_PATH', live):
                report = migration.freeze(frozen)
                self.assertEqual(migration.read_bundle(frozen), group())
                self.assertEqual(live.read_bytes(), original)
                self.assertNotIn('PRIVATE_SECRET', frozen.read_text())
                self.assertFalse(report['postgresql_acessado'])
                with self.assertRaises(FileExistsError):
                    migration.freeze(frozen)

    def test_source_change_blocks_copy_but_other_groups_may_change(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            frozen = Path(directory) / 'frozen.json'
            changed = group()
            changed['records'][0]['comentario'] = 'changed'
            with patch.object(migration.source, 'read', side_effect=[encode(state()), encode(state(changed))]):
                with self.assertRaises(ValueError):
                    migration.freeze(frozen)
            self.assertFalse(frozen.exists())
            with patch.object(migration.source, 'read', side_effect=[
                    encode(state()), encode(state(other={'changed': True})), encode(group())]):
                migration.freeze(frozen)

    def test_rollback_wrapper_never_commits_even_on_failure(self):
        for fail in (False, True):
            connection = Mock(autocommit=False)
            factory = Mock(return_value=connection)
            repo = migration.rehearsal_repository(DATABASE, connection_factory=factory)
            try:
                with repo._connection_factory(read_only=False):
                    if fail:
                        raise ValueError('PRIVATE')
            except ValueError:
                self.assertTrue(fail)
            connection.rollback.assert_called_once_with()
            connection.close.assert_called_once_with()
            connection.commit.assert_not_called()
        connection = Mock(autocommit=True)
        repo = migration.rehearsal_repository(DATABASE, connection_factory=lambda **kw: connection)
        with self.assertRaises(repository.VPNObservationError):
            with repo._connection_factory():
                self.fail('autocommit must be refused')
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()

    def test_production_and_wrong_sql_identity_refused(self):
        for name in ('sentinel', 'postgres', DATABASE + '_extra', DATABASE.upper()):
            factory = Mock()
            with self.assertRaises(repository.VPNObservationError):
                migration.rehearsal_repository(name, connection_factory=factory)
            factory.assert_not_called()
        repo = migration.rehearsal_repository(DATABASE, connection_factory=Mock())
        cursor = Mock()
        for identity in (('sentinel', 'sentinel_collector', 5433),
                         (DATABASE, 'sentinel_admin', 5433), (DATABASE, 'sentinel_collector', 5432)):
            cursor.fetchone.return_value = identity
            with self.assertRaises(repository.VPNObservationError):
                repo._identity_validator(cursor)

    def test_rehearsal_proves_empty_after_rollback_and_preserved_mirror(self):
        payload = group()
        digest = migration.source.simulate(payload, now=NOW)['digest_carga']
        repo = Mock()
        repo.read.side_effect = [repository.VPNObservationError('nao_inicializado')] * 2
        def initialize(data, *, verify_source):
            self.assertTrue(verify_source())
            return repository.ObservationSnapshot(1, deepcopy(data))
        repo.initialize.side_effect = initialize
        with patch.object(migration, 'read_bundle', return_value=payload), patch.object(
                migration, 'fingerprint', side_effect=[b'private', b'private']):
            report = migration.rehearse(repo, Path('not-opened'), digest)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_executado'])
        self.assertFalse(report['projecao_normalizada_gravada_nesta_etapa'])
        self.assertNotIn('private', json.dumps(report))
        self.assertEqual(repo.read.call_count, 2)
        # A row surviving rollback or a changed mirror invalidates the rehearsal.
        for survived, fingerprint in ((True, [b'a', b'a']), (False, [b'a', b'b'])):
            repo.read.side_effect = [repository.VPNObservationError('nao_inicializado'),
                repository.ObservationSnapshot(1, payload) if survived else
                repository.VPNObservationError('nao_inicializado')]
            with patch.object(migration, 'read_bundle', return_value=payload), patch.object(
                    migration, 'fingerprint', side_effect=fingerprint):
                with self.assertRaises(repository.VPNObservationError):
                    migration.rehearse(repo, Path('not-opened'), digest)

    def test_wrong_digest_blocks_sql_and_invalid_context_is_sanitized(self):
        repo = Mock()
        with patch.object(migration, 'read_bundle', return_value=group()):
            with self.assertRaises(repository.VPNObservationError):
                migration.rehearse(repo, Path('not-opened'), 'a' * 64)
        repo.read.assert_not_called()
        with patch.dict('os.environ', COMPUTERNAME='NOT_RIGEL'), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(migration.main(['--freeze-to', 'not-created']), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result['etapa'], 'validacao_contexto')
        self.assertFalse(result['commit_executado'])


if __name__ == '__main__':
    unittest.main()
