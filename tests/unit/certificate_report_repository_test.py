from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import certificate_report_repository as repository


def sample():
    return [{'Thumbprint': 'a' * 40, 'Subject': 'CN=PRIVATE_\u00e9', 'Issuer': 'PRIVATE_ISSUER',
             'NotAfter': '2026-12-15T10:00:00'},
            {'thumbprint': 'b' * 40, 'subject': None, 'issuer': '', 'notAfter': 'invalid'}]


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
        if sql.startswith('INSERT INTO operacional.certificate_report_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_CERTIFICATE')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE operacional.certificate_report_runtime'):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, self.row[1], []) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result


class CertificateReportRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.CertificateReportRepository(connection_factory=self.db.connection)

    def test_exact_envelope_order_aliases_unicode_duplicates_and_dates_are_preserved(self):
        payload = sample() + sample()[:1]
        result = self.repo.initialize(payload)
        self.assertEqual(self.repo.read().payload, payload)
        self.assertNotIn('PRIVATE', repr(result))
        self.assertEqual(self.db.calls, [False, True])
        payload[0]['Subject'] = 'changed'
        result.payload.clear()
        self.assertEqual(self.repo.read().payload, sample() + sample()[:1])

    def test_single_object_null_and_missing_fields_are_not_filled_or_inferred(self):
        self.repo.initialize({'Thumbprint': None, 'NotAfter': ''})
        self.assertEqual(self.repo.read().payload, {'Thumbprint': None, 'NotAfter': ''})
        self.repo.save({}, expected_revision=1)
        self.assertEqual(self.repo.read().payload, {})

    def test_confirmed_empty_is_different_from_missing_authority(self):
        with self.assertRaises(repository.CertificateReportError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.repo.initialize([])
        self.assertEqual(self.repo.read().payload, [])

    def test_published_read_requires_timezone_and_returns_persistence_time_not_collection(self):
        with self.assertRaises(repository.CertificateReportError):
            self.repo.read_published()
        self.repo.initialize(sample())
        self.assertEqual(self.repo.read_published().stored_at, self.db.stored_at)
        self.db.stored_at = datetime(2026, 12, 15)
        with self.assertRaises(repository.CertificateReportError):
            self.repo.read_published()

    def test_duplicate_initialization_and_concurrent_publications_never_overwrite(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.CertificateReportError):
            self.repo.initialize([])
        first, second = self.repo.read(), self.repo.read()
        self.repo.save([first.payload[0]], expected_revision=first.revision)
        with self.assertRaises(repository.CertificateReportError) as error:
            self.repo.save(second.payload, expected_revision=second.revision)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, sample()[:1])

    def test_secrets_unknown_fields_nontext_and_conflicting_aliases_fail_before_connect(self):
        invalid = (None, 1, 'text', [None], [[{}]], {'pfx': 'PRIVATE'}, {'host': 'PRIVATE'},
                   {'thumbprint': {'credential_ref': 'PRIVATE'}}, {'subject': True},
                   {'notAfter': float('nan')}, {'subject': 'a\x00b'}, {'subject': '\ud800'}, {'issuer': 'x' * 4001},
                   {'Subject': 'a', 'subject': 'b'})
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(repository.CertificateReportError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_invalid_revisions_and_size_do_not_connect(self):
        for revision in (None, True, 0, -1, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.CertificateReportError):
                self.repo.save(sample(), expected_revision=revision)
        with self.assertRaises(repository.CertificateReportError):
            self.repo.initialize([{'subject': 'x' * 4000}] * 2100)
        self.assertEqual(self.db.calls, [])

    def test_commit_failure_preserves_last_report_and_hides_driver_details(self):
        self.repo.initialize(sample())
        self.db.fail_commit = True
        with self.assertRaises(repository.CertificateReportError) as error:
            self.repo.save([], expected_revision=1)
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row, (1, 1, sample()))

    def test_corrupt_return_or_changed_source_rolls_back_initialization(self):
        self.db.corrupt_return = True
        with self.assertRaises(repository.CertificateReportError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        self.db.corrupt_return = False
        for callback in (lambda: False, lambda: (_ for _ in ()).throw(RuntimeError('PRIVATE'))):
            with self.assertRaises(repository.CertificateReportError):
                self.repo.initialize(sample(), verify_source=callback)
            self.assertIsNone(self.db.row)

    def test_identity_and_production_guards_precede_credential_access_or_writes(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.CertificateReportError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.CertificateReportError):
                    repository.CertificateReportRepository().read()
                connect.assert_not_called()

    def test_repository_never_opens_files_vault_or_equipment_in_synthetic_transactions(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No files')), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No files')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            self.repo.initialize(sample())
            self.repo.read()
        self.assertTrue(all('PRIVATE' not in sql for sql in self.db.sql))
        self.assertFalse(any('certificados_legados' in sql for sql in self.db.sql))

    def test_private_schema_and_no_legacy_modifications_or_delete_grant(self):
        ddl = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/042_certificate_report_repository.sql').read_text(encoding='utf-8')
        self.assertIn("jsonb_typeof(relatorio) IN ('object','array')", ddl)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        self.assertIn('GRANT UPDATE (relatorio,revisao,atualizado_em)', ddl)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'certificados_legados', 'CREATE ROLE'):
            self.assertNotIn(forbidden, ddl)


if __name__ == '__main__':
    unittest.main()
