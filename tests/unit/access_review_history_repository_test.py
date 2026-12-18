from contextlib import contextmanager
from copy import deepcopy
import json
import unittest

from services import access_review_history_repository as repo


def sample():
    job = {'id': 'id-private', 'kind': 'revisao_acessos', 'status': 'completed', 'created_at': 1.25,
           'message': 'PRIVATE message', 'meta': {'attribution': {'trigger': 'manual', 'requester': 'PRIVATE author'},
              '_automate': {'state': 'executing', 'process': {'pid': 123, 'created': 1.0}},
              'events': [{'status': 'failed'}, {'status': 'completed'}]},
           'result': {'success': False, 'outcome': 'warning'}}
    audit = {'execucao_id': 'id-private', 'status': 'FALHA', 'data': '2026-12-18T10:00:00-03:00',
             'mensagem': 'PRIVATE audit', 'resumo': {'auditorias': [{'status': 'FALHA'}]}}
    return {'version': 1, 'last_admission_order': 7,
        'jobs': [{'id': job['id'], 'admission_order': 7, 'created': 1.25, 'state': 'completed',
                  'payload': json.dumps(job, ensure_ascii=False, indent=2)}],
        'executions': [{'execution_id': audit['execucao_id'], 'occurred_at': audit['data'], 'status': 'FALHA',
                        'payload_json': json.dumps(audit), 'created_at': '2026-12-18T13:00:01+00:00'}]}


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only, self.rows = model, read_only, []

    def __enter__(self): return self
    def __exit__(self, *args): return False
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows

    def execute(self, sql, params=()):
        self.model.calls.append((sql, params, self.read_only))
        self.rows = []
        if sql.startswith(('SET ', 'SELECT pg_advisory')):
            return
        if sql == repo.MARKER:
            self.rows = [self.model.marker] if self.model.marker else []
        elif sql.startswith('SELECT count(*) FROM operacional.'):
            name = sql.split('.')[-1]
            count = int(self.model.marker is not None) if name == 'access_review_history_runtime' else len(self.model.tables[name])
            self.rows = [(count,)]
        elif sql.startswith('SELECT '):
            columns = sql[7:].split(' FROM ')[0].split(',')
            table = sql.split('FROM operacional.')[1].split()[0]
            self.rows = [tuple(row[key] for key in columns) for row in self.model.tables[table]]
        elif self.read_only:
            raise AssertionError('readonly write')
        elif sql.startswith('INSERT INTO operacional.access_review_history_runtime '):
            self.model.marker = (1, 1, params[0])
            if self.model.corrupt:
                self.model.tables['access_review_jobs'][0]['payload'] += ' '
        elif sql.startswith('INSERT INTO operacional.'):
            table = sql.split('operacional.')[1].split()[0]
            columns = sql.split('(')[1].split(')')[0].split(',')
            self.model.tables[table].append(dict(zip(columns, params)))
        else:
            raise AssertionError('unexpected SQL')


class Model:
    def __init__(self):
        self.marker = None
        self.tables = {name: [] for name in repo.TABLES.values()}
        self.calls = []
        self.commits = self.rollbacks = 0
        self.corrupt = False

    @contextmanager
    def connect(self, *, read_only=False):
        before = deepcopy((self.marker, self.tables))
        try:
            yield type('Connection', (), {'cursor': lambda connection: Cursor(self, read_only)})()
            self.commits += not read_only
        except Exception:
            self.marker, self.tables = before
            self.rollbacks += 1
            raise

    def repo(self):
        return repo.AccessReviewHistoryRepository(connection_factory=self.connect, identity_validator=lambda c: None)


class AccessReviewHistoryRepositoryTest(unittest.TestCase):
    def initialize(self, model, **overrides):
        return model.repo().initialize(sample(), verify_sources=overrides.get('verify_sources', lambda: True))

    def test_exact_payload_text_fifo_epoch_offsets_events_and_failed_outcomes_survive(self):
        model = Model()
        snapshot = self.initialize(model)
        self.assertEqual(snapshot.payload, sample())
        self.assertEqual(model.repo().read().payload, sample())
        raw = json.loads(snapshot.payload['jobs'][0]['payload'])
        self.assertEqual(raw['status'], 'completed')
        self.assertFalse(raw['result']['success'])
        self.assertEqual(snapshot.payload['executions'][0]['status'], 'FALHA')
        self.assertNotIn('PRIVATE', repr(snapshot))

    def test_replay_partial_authority_and_active_jobs_are_blocked(self):
        model = Model()
        self.initialize(model)
        with self.assertRaises(repo.AccessReviewHistoryError):
            self.initialize(model)
        self.assertEqual(model.commits, 1)
        partial = Model()
        partial.tables['access_review_jobs'] = sample()['jobs']
        with self.assertRaises(repo.AccessReviewHistoryError):
            self.initialize(partial)
        active = sample()
        active['jobs'][0]['state'] = 'running'
        data = json.loads(active['jobs'][0]['payload'])
        data['status'] = 'running'
        active['jobs'][0]['payload'] = json.dumps(data)
        with self.assertRaises(repo.AccessReviewHistoryError) as caught:
            Model().repo().initialize(active, verify_sources=lambda: True)
        self.assertEqual(caught.exception.code, 'fonte_ativa')

    def test_source_change_and_any_final_read_divergence_roll_back_all_tables(self):
        for corrupt in (False, True):
            model = Model()
            model.corrupt = corrupt
            with self.assertRaises(repo.AccessReviewHistoryError):
                self.initialize(model, verify_sources=lambda: corrupt)
            self.assertIsNone(model.marker)
            self.assertTrue(all(not rows for rows in model.tables.values()))
            self.assertEqual(model.commits, 0)

    def test_source_is_checked_before_and_after_writing(self):
        checks = iter([True, False])
        model = Model()
        with self.assertRaises(repo.AccessReviewHistoryError):
            self.initialize(model, verify_sources=lambda: next(checks))
        self.assertIsNone(model.marker)
        self.assertEqual(model.rollbacks, 1)

    def test_public_digest_excludes_authors_text_and_process_metadata(self):
        first, second = sample(), sample()
        data = json.loads(second['jobs'][0]['payload'])
        data['message'] = 'OTHER PRIVATE'
        data['meta']['attribution']['requester'] = 'OTHER AUTHOR'
        data['meta']['_automate']['process']['pid'] = 999
        second['jobs'][0]['payload'] = json.dumps(data)
        self.assertEqual(repo.public_digest(first), repo.public_digest(second))

    def test_secret_keys_signed_urls_and_duplicate_json_keys_are_blocked(self):
        for payload in ('{"password":"SECRET"}', '{"nested":{"client_secret":"SECRET"}}',
                        '{"url":"https://example.invalid/?sig=SECRET"}', '{"id":1,"id":2}',
                        '{"value":NaN}', '{"value":"Bearer abcdefgh1234"}'):
            with self.subTest(payload=payload), self.assertRaises(repo.AccessReviewHistoryError):
                repo.parse_payload(payload)

    def test_attribution_is_preserved_but_technical_username_requires_mapping(self):
        data = sample()
        self.assertEqual(repo.validate(data), data)
        payload = json.loads(data['jobs'][0]['payload'])
        payload['meta']['username'] = 'TECHNICAL PRIVATE'
        data['jobs'][0]['payload'] = json.dumps(payload)
        with self.assertRaises(repo.AccessReviewHistoryError) as caught:
            repo.validate(data)
        self.assertEqual(caught.exception.code, 'campos_de_acesso_pendentes')

    def test_duplicate_orders_id_mismatch_invalid_epoch_and_new_fields_are_not_silently_fixed(self):
        for change in (lambda data: data['jobs'].append(deepcopy(data['jobs'][0])),
                       lambda data: data['jobs'][0].update(created=True),
                       lambda data: data['jobs'][0].update(created=float('inf')),
                       lambda data: data['jobs'][0].update(id='different'),
                       lambda data: data['jobs'][0].update(extra='PRIVATE'),
                       lambda data: data['executions'][0].update(occurred_at='2026-12-18T10:00:00')):
            value = sample()
            change(value)
            with self.assertRaises(repo.AccessReviewHistoryError):
                repo.validate(value)

    def test_uninitialized_read_and_readonly_transaction_contract(self):
        model = Model()
        with self.assertRaises(repo.AccessReviewHistoryError) as caught:
            model.repo().read()
        self.assertEqual(caught.exception.code, 'nao_inicializado')
        self.initialize(model)
        lock = next(i for i, (sql, _, _) in enumerate(model.calls) if 'pg_advisory' in sql)
        insert = next(i for i, (sql, _, _) in enumerate(model.calls) if sql.startswith('INSERT'))
        self.assertLess(lock, insert)
        model.calls.clear()
        model.repo().read()
        self.assertTrue(all(read_only and sql.startswith(('SET', 'SELECT')) for sql, _, read_only in model.calls))


if __name__ == '__main__':
    unittest.main()
