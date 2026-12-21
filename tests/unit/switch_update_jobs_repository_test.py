from contextlib import contextmanager
from copy import deepcopy
import unittest

from services import switch_update_jobs_repository as repository


def sample():
    job = {key: None if key in repository.NULLABLE['jobs'] else 0 if key in repository.INTEGER_FIELDS
           else 'PRIVATE' for key in repository.COLUMNS['jobs']}
    job.update(id='job-1', owner='OWNER_PRIVATE', created_at_utc='2026-12-17T10:00:00-03:00',
               scheduled_at_utc='2026-12-17T13:00:00+00:00', started_at_utc='2026-12-17T13:00:00+00:00',
               finished_at_utc='2026-12-17T13:05:00+00:00', status='completed', percent=100,
               attempt_count=1, max_attempts=1, is_core=0,
               username_ref=repository.reference('job-1', 'username'))
    attempt = {key: 'PRIVATE' for key in repository.COLUMNS['attempts']}
    attempt.update(id=1, schedule_id='job-1', attempt_number=1, status='completed',
                   started_at_utc='2026-12-17T13:00:00+00:00', finished_at_utc='2026-12-17T13:05:00+00:00')
    return {'version': 1, 'jobs': [job], 'attempts': [attempt], 'drafts': [], 'last_attempt_id': 7}


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only, self.result = model, read_only, []

    def __enter__(self): return self
    def __exit__(self, *args): return False
    def fetchone(self): return self.result[0] if self.result else None
    def fetchall(self): return self.result

    def execute(self, sql, params=()):
        self.model.calls.append((sql, params, self.read_only))
        self.result = []
        if sql.startswith('SET ') or sql.startswith('SELECT pg_advisory_xact_lock'):
            return
        if sql == repository.READ_MARKER:
            self.result = [self.model.marker] if self.model.marker is not None else []
            return
        if sql.startswith('SELECT count(*) FROM operacional.'):
            table = sql.split('.')[-1]
            count = int(self.model.marker is not None) if table == 'switch_update_jobs_runtime' else len(self.model.tables[table])
            self.result = [(count,)]
            return
        if sql.startswith('SELECT '):
            table = sql.split(' FROM operacional.')[1].split()[0]
            columns = sql[7:].split(' FROM ')[0].split(',')
            self.result = [tuple(row[key] for key in columns) for row in sorted(self.model.tables[table], key=lambda row: row['id'])]
            return
        if self.read_only:
            raise AssertionError('Write in a read-only transaction')
        if sql.startswith('INSERT INTO operacional.switch_update_jobs_runtime '):
            self.model.marker = (1, 1, params[0])
            if self.model.corrupt_final_read:
                self.model.tables['switch_update_jobs'][0]['message'] = 'CHANGED_PRIVATE'
            return
        if sql.startswith('INSERT INTO operacional.'):
            table = sql.split('operacional.')[1].split()[0]
            columns = sql.split('(')[1].split(')')[0].split(',')
            self.model.tables[table].append(dict(zip(columns, params)))
            return
        raise AssertionError('Unexpected SQL')


class Model:
    def __init__(self):
        self.marker = None
        self.tables = {table: [] for table in repository.TABLES.values()}
        self.calls = []
        self.commits = self.rollbacks = 0
        self.corrupt_final_read = False

    @contextmanager
    def connect(self, *, read_only):
        before = deepcopy((self.marker, self.tables))
        try:
            yield type('Connection', (), {'cursor': lambda connection: Cursor(self, read_only)})()
            self.commits += not read_only
        except Exception:
            self.marker, self.tables = before
            self.rollbacks += 1
            raise

    def repo(self):
        return repository.SwitchUpdateJobsRepository(connection_factory=self.connect, identity_validator=lambda cursor: None)


class SwitchUpdateJobsRepositoryTest(unittest.TestCase):
    def initialize(self, model, **overrides):
        options = {'verify_source': lambda: True, 'verify_references': lambda references: True, **overrides}
        return model.repo().initialize(sample(), **options)

    def test_round_trip_preserves_all_fields_exactly_including_offsets_and_old_counter(self):
        model = Model()
        initial = self.initialize(model)
        read = model.repo().read()
        self.assertEqual(read.payload, sample())
        self.assertEqual(read.revision, 1)
        self.assertEqual(initial.payload, read.payload)
        self.assertEqual(model.commits, 1)
        read.payload['jobs'][0]['message'] = 'MODIFIED'
        self.assertEqual(model.repo().read().payload, sample())
        self.assertNotIn('PRIVATE', repr(read))

    def test_missing_authority_and_repeated_initialization_do_not_overwrite_data(self):
        model = Model()
        with self.assertRaises(repository.SwitchJobsError) as caught:
            model.repo().read()
        self.assertEqual(caught.exception.code, 'nao_inicializado')
        self.initialize(model)
        before = deepcopy(model.tables)
        with self.assertRaises(repository.SwitchJobsError):
            self.initialize(model)
        self.assertEqual(model.tables, before)

    def test_existing_rows_without_marker_also_block_initialization(self):
        model = Model()
        model.tables['switch_update_jobs'] = sample()['jobs']
        with self.assertRaises(repository.SwitchJobsError):
            self.initialize(model)
        self.assertIsNone(model.marker)

    def test_source_change_rolls_back_marker_jobs_and_attempts(self):
        model = Model()
        with self.assertRaises(repository.SwitchJobsError):
            self.initialize(model, verify_source=lambda: False)
        self.assertIsNone(model.marker)
        self.assertTrue(all(not rows for rows in model.tables.values()))
        self.assertEqual(model.commits, 0)
        self.assertEqual(model.rollbacks, 1)

    def test_missing_vault_reference_blocks_all_inserts(self):
        model = Model()
        seen = []
        with self.assertRaises(repository.SwitchJobsError) as caught:
            self.initialize(model, verify_references=lambda refs: seen.extend(refs))
        self.assertEqual(caught.exception.code, 'credenciais_pendentes')
        self.assertEqual(seen, [repository.reference('job-1', 'username')])
        self.assertFalse(any(sql.startswith('INSERT') for sql, _, _ in model.calls))

    def test_changed_final_read_rolls_back_everything(self):
        model = Model()
        model.corrupt_final_read = True
        with self.assertRaises(repository.SwitchJobsError):
            self.initialize(model)
        self.assertIsNone(model.marker)
        self.assertTrue(all(not rows for rows in model.tables.values()))

    def test_source_verifier_must_return_exact_true(self):
        model = Model()
        with self.assertRaises(repository.SwitchJobsError):
            self.initialize(model, verify_source=lambda: 1)
        self.assertEqual(model.commits, 0)

    def test_source_must_be_closed_and_without_live_credentials_before_any_insert(self):
        for status in ('scheduled', 'running', 'needs_review'):
            model = Model()
            payload = sample()
            payload['jobs'][0]['status'] = status
            with self.assertRaises(repository.SwitchJobsError) as caught:
                model.repo().initialize(payload, verify_source=lambda: True, verify_references=lambda refs: True)
            self.assertEqual(caught.exception.code, 'fonte_ativa')
            self.assertEqual(model.calls, [])

    def test_relations_duplicate_keys_types_and_unknown_secret_fields_are_rejected(self):
        for change in (
            lambda data: data['attempts'][0].update(schedule_id='unknown'),
            lambda data: data['attempts'].append(deepcopy(data['attempts'][0])),
            lambda data: data['jobs'][0].update(credential_blob=b'PRIVATE'),
            lambda data: data['jobs'][0].update(username='PRIVATE'),
            lambda data: data['jobs'][0].update(username_ref='OTHER_PRIVATE'),
            lambda data: data['jobs'][0].update(max_attempts=True),
            lambda data: data['jobs'][0].update(created_at_utc='2026-12-17T12:00:00'),
            lambda data: data.update(last_attempt_id=0),
        ):
            payload = sample()
            change(payload)
            with self.assertRaises(repository.SwitchJobsError):
                repository.validate_payload(payload)

    def test_legacy_nullable_attempt_message_is_preserved(self):
        payload = sample()
        payload['attempts'][0]['message'] = None
        self.assertIsNone(repository.validate_payload(payload)['attempts'][0]['message'])

    def test_public_digest_does_not_hash_arbitrary_messages_or_access_metadata(self):
        payload = sample()
        digest = repository.public_digest(payload)
        payload['jobs'][0].update(message='DIFFERENT_PRIVATE', error='ERROR_PRIVATE', host='OTHER_PRIVATE', url='URL_PRIVATE')
        self.assertEqual(repository.public_digest(payload), digest)
        payload['jobs'][0]['status'] = 'failed'
        self.assertNotEqual(repository.public_digest(payload), digest)

    def test_read_is_readonly_and_write_takes_fence_before_any_insert(self):
        model = Model()
        self.initialize(model)
        lock = next(index for index, call in enumerate(model.calls) if 'pg_advisory_xact_lock' in call[0])
        insert = next(index for index, call in enumerate(model.calls) if call[0].startswith('INSERT'))
        self.assertLess(lock, insert)
        model.calls.clear()
        model.repo().read()
        self.assertTrue(all(read_only for _, _, read_only in model.calls))
        self.assertTrue(all(sql.startswith(('SET', 'SELECT')) for sql, _, _ in model.calls))


if __name__ == '__main__':
    unittest.main()
