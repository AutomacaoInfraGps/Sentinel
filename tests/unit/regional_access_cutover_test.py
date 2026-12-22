from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import cutover_regional_access as cutover
from services import regional_access_repository as repository
from services import regional_access_storage as storage
from tests.unit.regional_access_repository_test import Cursor, Model, sample


class SchemaCursor(Cursor):
    def execute(self, query, params=None):
        if query.startswith('SELECT to_regclass'):
            self.model.statements.append(query)
            self.result = (self.model.present,)
        else:
            super().execute(query, params)


class SchemaModel(Model):
    present = True
    @contextmanager
    def connection(self, *, read_only):
        self.reads.append(read_only)
        cursor = SchemaCursor(self, read_only)
        yield cursor
        self.row = cursor.row


class RegionalAccessCutoverTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        instance = self.root/'instance'; instance.mkdir()
        folder = self.root/'regional-access-cutover-20261222_080000_123'; folder.mkdir()
        reviewed = self.root/'regional-access-rehearsal-20261221_164001_215'; reviewed.mkdir()
        self.source = folder/'permissoes-regionais.json'
        self.reviewed = reviewed/'permissoes-regionais.json'
        self.payload = sample()
        for path in (self.source, self.reviewed):
            path.write_text(json.dumps(self.payload), encoding='utf-8')
        self.digest = repository.public_digest(self.payload)
        self.model = SchemaModel()
        self.repo = repository.RegionalAccessRepository(connection_factory=self.model.connection)
        for target, value in (('CONFIG_PATH', instance/'regional-access-storage.json'),
                              ('REQUIRED_PATH', instance/'regional-access-sql-only.json')):
            ctx = patch.object(storage, target, value); ctx.start(); self.addCleanup(ctx.stop)
        for ctx in (patch.object(cutover.migration, 'assert_private_path'),
                    patch.object(cutover.simulation, 'read_sources', side_effect=lambda *args, **kwargs:deepcopy(self.payload)),
                    patch.dict(os.environ, COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production')):
            ctx.start(); self.addCleanup(ctx.stop)

    def test_full_load_re_read_and_selection(self):
        report = cutover.apply(self.repo, self.source, self.digest)
        self.assertTrue(report['commit_executado'])
        self.assertEqual(self.model.row[2], self.payload)
        self.assertFalse(storage.CONFIG_PATH.exists())
        checked = cutover.check_database(self.repo, source=self.source, expected=self.digest)
        self.assertTrue(checked['conteudo_integral_confere_com_origem'])
        self.assertFalse(checked['fonte_efetiva_no_processo_web_comprovada'])
        result = cutover.select(self.repo, self.source, self.digest)
        self.assertFalse(result['fallback_json'])
        self.assertTrue(storage.enabled())
        self.assertEqual(self.model.row[1], 1)

    def test_existing_authority_never_initializes_again(self):
        cutover.apply(self.repo, self.source, self.digest)
        self.model.statements.clear()
        with self.assertRaises(repository.RegionalAccessError): cutover.apply(self.repo, self.source, self.digest)
        self.assertFalse(any(q.startswith('INSERT') for q in self.model.statements))
        self.assertFalse(storage.CONFIG_PATH.exists())

    def test_private_actor_difference_blocks_review_even_when_digest_matches(self):
        self.payload['audit']['events'][0]['actor'] = 'PRIVATE_OTHER_ACTOR'
        self.assertEqual(repository.public_digest(self.payload), self.digest)
        with self.assertRaises(repository.RegionalAccessError): cutover.reviewed_source(self.reviewed, self.digest)

    def test_capture_re_reads_full_copy_and_never_overwrites_existing_file(self):
        self.source.unlink()
        report = cutover.capture(self.source, self.reviewed, self.digest)
        self.assertTrue(report['conteudo_integral_confere_com_copia_revisada'])
        self.assertEqual(cutover.migration.read_bundle(self.source), self.payload)
        with self.assertRaises(FileExistsError): cutover.capture(self.source, self.reviewed, self.digest)

    def test_sql_private_actor_divergence_blocks_selection_despite_same_digest(self):
        cutover.apply(self.repo, self.source, self.digest)
        self.model.row[2]['audit']['events'][0]['source_ip'] = 'PRIVATE_OTHER_IP'
        self.assertEqual(repository.public_digest(self.model.row[2]), self.digest)
        with self.assertRaises(repository.RegionalAccessError): cutover.select(self.repo, self.source, self.digest)
        self.assertFalse(storage.REQUIRED_PATH.exists())
        with self.assertRaises(repository.RegionalAccessError):
            cutover.check_database(self.repo, source=self.source, expected=self.digest)

    def test_source_change_inside_transaction_rolls_back(self):
        original = cutover.require_live_equal
        calls = []
        def change(path, payload):
            calls.append(True)
            if len(calls) == 2:
                self.payload['audit']['events'][0]['actor'] = 'PRIVATE_OTHER'
            return original(path, payload)
        with patch.object(cutover, 'require_live_equal', side_effect=change):
            with self.assertRaises(repository.RegionalAccessError): cutover.apply(self.repo, self.source, self.digest)
        self.assertIsNone(self.model.row)
        self.assertFalse(storage.REQUIRED_PATH.exists())

    def test_post_commit_change_never_selects_backend(self):
        original = cutover.require_live_equal
        calls = []
        def change(path, payload):
            calls.append(True)
            if len(calls) == 3:
                self.payload['audit']['events'][0]['actor'] = 'PRIVATE_OTHER'
            return original(path, payload)
        with patch.object(cutover, 'require_live_equal', side_effect=change):
            with self.assertRaises(repository.RegionalAccessError): cutover.apply(self.repo, self.source, self.digest)
        self.assertIsNotNone(self.model.row)
        self.assertFalse(storage.REQUIRED_PATH.exists())
        with self.assertRaises(repository.RegionalAccessError): cutover.select(self.repo, self.source, self.digest)

    def test_partial_flag_can_finish_only_with_matching_sql_and_exact_bytes(self):
        cutover.apply(self.repo, self.source, self.digest)
        storage.REQUIRED_PATH.write_bytes(b'{"version":1}')
        cutover.select(self.repo, self.source, self.digest)
        self.assertTrue(storage.enabled())
        before = self.model.row
        cutover.select(self.repo, self.source, self.digest)
        self.assertEqual(self.model.row, before)

    def test_divergent_flag_is_not_overwritten_and_other_flag_not_created(self):
        cutover.apply(self.repo, self.source, self.digest)
        storage.CONFIG_PATH.write_bytes(b'{"backend":"WRONG"}')
        with self.assertRaises(repository.RegionalAccessError): cutover.select(self.repo, self.source, self.digest)
        self.assertFalse(storage.REQUIRED_PATH.exists())
        self.assertEqual(storage.CONFIG_PATH.read_bytes(), b'{"backend":"WRONG"}')

    def test_unknown_or_newer_revision_cannot_select_initial_state(self):
        for revision in (2, 3):
            self.model.row = (1, revision, deepcopy(self.payload))
            with self.assertRaises(repository.RegionalAccessError): cutover.select(self.repo, self.source, self.digest)
        self.assertFalse(storage.REQUIRED_PATH.exists())

    def test_readonly_audit_never_reads_json_or_writes_flags(self):
        self.model.row = (1, 3, deepcopy(self.payload))
        with patch.object(cutover.migration, 'read_bundle', side_effect=AssertionError('JSON read')):
            result = cutover.check_database(self.repo)
        self.assertEqual(result['revisao'], 3)
        self.assertFalse(result['cadastro_json_lido'])
        self.assertTrue(all(self.model.reads))
        self.assertFalse(storage.CONFIG_PATH.exists())

    def test_absent_schema_and_empty_authority_are_distinguished(self):
        self.model.present = False
        self.assertEqual(cutover.check_database(self.repo)['schema_sql'], 'ausente')
        self.model.present = True
        self.assertTrue(cutover.check_database(self.repo)['destino_vazio'])

    def test_apply_refuses_any_existing_flag(self):
        storage.REQUIRED_PATH.write_text('null', encoding='utf-8')
        with self.assertRaises(repository.RegionalAccessError): cutover.apply(self.repo, self.source, self.digest)
        self.assertEqual(self.model.statements, [])

    def test_cli_requires_writer_pause_before_constructing_repository(self):
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(cutover.repository, 'RegionalAccessRepository') as constructor, \
                redirect_stdout(io.StringIO()):
            code = cutover.main(['--apply', '--source', str(self.source), '--expected-digest', self.digest])
        self.assertEqual(code, 1)
        constructor.assert_not_called()


if __name__ == '__main__':
    unittest.main()
