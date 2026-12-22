from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import replication_report_repository as repository


def sample():
    return {'local': {'timestamp': '2026-12-15T10:03:56.510991',
        'total_servidores': 2, 'servidores_saudaveis': 1, 'servidores_problemas': 1,
        'servidores': [
            {'nome': 'PRIVATE_DC', 'tipo': 'Origem', 'status': 'OK', 'parceiros': 2,
             'falhas': 0, 'ultima_replicacao': '2026-12-15T10:00:00'},
            {'nome': 'PRIVATE_DC', 'tipo': 'Destino', 'status': 'OK', 'parceiros': '2', 'erros': '0'}],
        'erros_operacionais': ['PRIVATE_ERROR']},
        'publica': {'timestamp': '2026-12-15T07:18:29-03:00', 'controladores': 1,
            'replicacao_ok': 1, 'replicacao_erro': 0, 'status': 'erro', 'erros_operacionais': 1,
            'detalhes': {'controladores': [{'nome': 'PRIVATE_DC', 'erros': 0,
                'latencia': '00m:01s', 'sucesso_total': '2 / 2'}],
                'erros_operacionais': ['PRIVATE_ERROR']}}}


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.sql = []
        self.calls = []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = False
        self.corrupt_return = False
        self.stored_at = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_DETAIL')
        self.row = deepcopy(cursor.row)


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only = model, read_only
        self.row, self.result = deepcopy(model.row), None

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=None):
        self.model.sql.append(sql)
        if sql.startswith('SET '):
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if sql == repository.PUBLISHED_SQL:
            self.result = (*deepcopy(self.row), self.model.stored_at) if self.row is not None else None
            return
        if self.read_only:
            raise AssertionError('Write during read')
        if sql.startswith('INSERT INTO operacional.replication_report_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_CERTIFICATE')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE operacional.replication_report_runtime'):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, self.row[1], []) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result


class ReplicationReportRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.ReplicationReportRepository(connection_factory=self.db.connection)

    def test_both_sources_sections_order_dates_errors_and_numeric_text_are_preserved(self):
        original = sample()
        result = self.repo.initialize(original)
        self.assertEqual(self.repo.read().payload, sample())
        self.assertNotIn('PRIVATE', repr(result))
        original['local']['servidores'].clear()
        result.payload.clear()
        self.assertEqual(self.repo.read().payload, sample())
        self.assertEqual(self.db.calls, [False, True, True])

    def test_empty_explicit_lists_and_missing_source_are_not_missing_authority(self):
        with self.assertRaises(repository.ReplicationReportError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        payload = {'local': {'servidores': [], 'erros_operacionais': []}, 'publica': None}
        self.repo.initialize(payload)
        self.assertEqual(self.repo.read().payload, payload)

    def test_duplicate_rows_are_never_merged(self):
        payload = sample()
        payload['local']['servidores'] *= 2
        self.repo.initialize(payload)
        self.assertEqual(len(self.repo.read().payload['local']['servidores']), 4)

    def test_stale_revision_and_repeated_initialization_do_not_overwrite(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.ReplicationReportError):
            self.repo.initialize(sample())
        updated = sample()
        updated['publica'] = None
        self.repo.save(updated, expected_revision=1)
        with self.assertRaises(repository.ReplicationReportError) as error:
            self.repo.save(sample(), expected_revision=1)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, updated)

    def test_commit_failure_is_sanitized_without_confirmed_write(self):
        self.repo.initialize(sample())
        self.db.fail_commit = True
        with self.assertRaises(repository.ReplicationReportError) as error:
            self.repo.save({'local': None, 'publica': sample()['publica']}, expected_revision=1)
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row, (1, 1, sample()))

    def test_source_verifier_and_corrupt_return_revert_initialization(self):
        for callback in (lambda: False, lambda: (_ for _ in ()).throw(RuntimeError('PRIVATE'))):
            with self.assertRaises(repository.ReplicationReportError):
                self.repo.initialize(sample(), verify_source=callback)
            self.assertIsNone(self.db.row)
        self.db.corrupt_return = True
        with self.assertRaises(repository.ReplicationReportError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)

    def test_unknown_secret_fields_bad_types_and_unsafe_text_rejected_before_connection(self):
        invalid = [None, [], {}, {'local': None, 'publica': None}]
        for change in (
                lambda p: p['local'].update(password='PRIVATE'),
                lambda p: p['publica']['detalhes'].update(token='PRIVATE'),
                lambda p: p['local']['servidores'][0].update(credential_ref='PRIVATE'),
                lambda p: p['local']['servidores'][0].update(nome='bad' + chr(0) + 'text'),
                lambda p: p['local']['servidores'][0].update(nome=chr(0xd800)),
                lambda p: p['local']['servidores'][0].update(falhas=True),
                lambda p: p['local']['servidores'][0].update(falhas=-1),
                lambda p: p['local']['servidores'][0].update(falhas=float('nan')),
                lambda p: p['local'].update(total_servidores=2**64),
                lambda p: p['local'].update(erros_operacionais=[{}]),
                lambda p: p['local'].update(servidores=None),
                lambda p: p['local'].update(detalhes={'controladores': []})):
            payload = sample()
            change(payload)
            invalid.append(payload)
        for payload in invalid:
            with self.subTest(payload=repr(payload)), self.assertRaises(repository.ReplicationReportError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_invalid_revision_or_oversize_blocks_before_connect(self):
        for revision in (0, True, -1, None, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.ReplicationReportError):
                self.repo.save(sample(), expected_revision=revision)
        payload = sample()
        payload['local']['servidores'] = [{'nome': 'x' * 8000}] * 1100
        with self.assertRaises(repository.ReplicationReportError):
            self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_published_time_is_aware_persistence_time_not_collection(self):
        self.repo.initialize(sample())
        self.assertEqual(self.repo.read_published().stored_at, self.db.stored_at)
        self.db.stored_at = datetime(2026, 12, 15)
        with self.assertRaises(repository.ReplicationReportError):
            self.repo.read_published()

    def test_production_and_identity_guards_precede_secret_access_and_writes(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.ReplicationReportError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.ReplicationReportError):
                    repository.ReplicationReportRepository().read()
                connect.assert_not_called()

    def test_no_file_or_ad_access_and_no_legacy_table_writes(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No file')), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No file')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            self.repo.initialize(sample())
            self.repo.read()
        self.assertFalse(any('observacoes_replicacao_ad' in sql or 'PRIVATE' in sql for sql in self.db.sql))

    def test_schema_is_private_and_has_no_scheduler_or_legacy_migrations(self):
        ddl = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/043_replication_report_repository.sql').read_text(encoding='utf-8')
        self.assertIn("jsonb_typeof(relatorio) = 'object'", ddl)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        self.assertIn('GRANT UPDATE (relatorio,revisao,atualizado_em)', ddl)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'observacoes_replicacao_ad', 'CREATE ROLE'):
            self.assertNotIn(forbidden, ddl)


if __name__ == '__main__':
    unittest.main()
