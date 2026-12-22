"""Transactional model exercising real writers, not a PostgreSQL integration test."""

from contextlib import contextmanager
from copy import deepcopy
import unittest
from unittest.mock import patch

from services import regional_structure_repository as repository
from services import operational_server_postgres as servers
from services import regional_structure_write_guard as guard
from tests.unit.regional_structure_repository_test import Cursor, sample


class AtomicCursor(Cursor):
    def __init__(self, state, calls, *, fail=None, bad_counts=False):
        super().__init__(state['aggregate'], False)
        self.state, self.calls = state, calls
        self.fail, self.bad_counts = fail, bad_counts

    def execute(self, sql, params=None):
        self.calls.append(sql)
        if self.fail and self.fail in sql:
            raise RuntimeError('PRIVATE DRIVER DETAIL')
        if sql == guard.ISOLATION_SQL:
            self.result = ('read committed',)
            return
        if sql == guard.LOCK_SQL:
            return
        if sql.startswith(('SET ', 'LOCK ')):
            return
        if 'operacional.estrutura_regional_runtime' in sql:
            super().execute(sql, params)
            self.state['aggregate'] = deepcopy(self.row)
        elif sql == servers.MARKER_SQL:
            self.result = self.state['marker']
        elif sql == servers.COUNTS_SQL:
            self.result = ((-1, -1) if self.bad_counts else
                           (len(self.state['regionals']), len(self.state['servers'])))
        elif sql == servers.MONITORING_SQL:
            self.result = sorted((row[0], row[1], row[12]) for row in self.state['servers'])
        elif sql.startswith('UPDATE operacional.regionais '):
            self.state['regionals'] = []
        elif sql.startswith('UPDATE operacional.servidores '):
            self.state['servers'] = []
        elif sql.startswith('INSERT INTO operacional.regionais('):
            self.state['regionals'].append(params)
        elif sql.startswith('INSERT INTO operacional.servidores AS'):
            self.state['servers'].append(params)
        elif sql.startswith('INSERT INTO operacional.sincronizacoes_servidores'):
            self.state['marker'] = params
        else:
            raise AssertionError('Unexpected SQL in transactional model')

    def fetchall(self):
        return self.result


class AtomicModel:
    def __init__(self):
        self.state = {'aggregate': None, 'marker': None, 'regionals': [], 'servers': []}
        self.calls, self.commits, self.rollbacks = [], 0, 0
        self.fail, self.bad_counts, self.commit_failure = None, False, False
        self.cursor_type = AtomicCursor

    @contextmanager
    def connection(self, *, read_only):
        cursor = self.cursor_type(deepcopy(self.state), self.calls,
                              fail=self.fail, bad_counts=self.bad_counts)
        try:
            yield cursor
            if self.commit_failure:
                raise RuntimeError('PRIVATE COMMIT DETAIL')
            self.state = cursor.state
            self.commits += 1
        except Exception:
            self.rollbacks += 1
            raise


class RegionalStructureAtomicProjectionTest(unittest.TestCase):
    def setUp(self):
        identity = patch('services.operational_postgres._identity')
        identity.start()
        self.addCleanup(identity.stop)
        self.reset_database()

    def reset_database(self):
        self.db = AtomicModel()
        self.repo = repository.RegionalStructureRepository(connection_factory=self.db.connection)

    def changed(self):
        payload = sample()
        payload['configuracao']['ultima_atualizacao'] = '2026-12-14T10:02:00'
        payload['regionais']['REG_TESTE']['nome'] = 'Edited'
        return payload

    def test_initialize_writes_aggregate_catalog_and_marker_in_one_transaction(self):
        self.repo.initialize(sample())
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.db.state['regionals'], [('REG_TESTE', 'Synthetic')])
        self.assertEqual(len(self.db.state['servers']), 1)
        self.assertEqual(self.db.state['marker'][1], servers.prepare_server_snapshot(sample()).digest)
        self.assertEqual(sum(sql.startswith('SET TRANSACTION') for sql in self.db.calls), 1)
        self.assertTrue(self.db.calls[-1].startswith('INSERT INTO operacional.sincronizacoes_servidores'))
        self.assertFalse(any('DELETE' in sql or 'TRUNCATE' in sql for sql in self.db.calls))
        self.assertTrue(any('EXCLUDED.ultima_verificacao >= s.ultima_verificacao' in sql
                            for sql in self.db.calls))
        self.assertNotIn('credential_ref', repr(self.db.state['servers']))

    def test_save_updates_both_and_stale_revision_never_projects(self):
        self.repo.initialize(sample())
        self.repo.save(self.changed(), expected_revision=1)
        before = deepcopy(self.db.state)
        self.db.calls.clear()
        with self.assertRaises(repository.RegionalStructureError) as error:
            self.repo.save(sample(), expected_revision=1)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.db.state, before)
        self.assertFalse(any(sql.startswith('LOCK ') for sql in self.db.calls))
        self.assertEqual(before['aggregate'][1], 2)
        self.assertEqual(before['regionals'], [('REG_TESTE', 'Edited')])

    def test_projection_failure_reverts_initialize_and_save(self):
        for initialized in (False, True):
            with self.subTest(initialized=initialized):
                self.reset_database()
                if initialized:
                    self.repo.initialize(sample())
                before = deepcopy(self.db.state)
                self.db.fail = 'INSERT INTO operacional.servidores AS'
                with self.assertRaises(repository.RegionalStructureError) as error:
                    if initialized:
                        self.repo.save(self.changed(), expected_revision=1)
                    else:
                        self.repo.initialize(sample())
                self.assertNotIn('PRIVATE', str(error.exception))
                self.assertEqual(self.db.state, before)
                self.assertEqual(self.db.rollbacks, 1)

    def test_bad_readback_and_commit_failure_revert_both(self):
        for failure in ('bad_counts', 'commit_failure'):
            with self.subTest(failure=failure):
                self.reset_database()
                self.repo.initialize(sample())
                before = deepcopy(self.db.state)
                setattr(self.db, failure, True)
                with self.assertRaises(repository.RegionalStructureError):
                    self.repo.save(self.changed(), expected_revision=1)
                self.assertEqual(self.db.state, before)

    def test_older_or_same_time_conflicting_publication_cannot_advance_aggregate(self):
        self.repo.initialize(sample())
        before = deepcopy(self.db.state)
        for time in ('2026-12-14T10:00:00', '2026-12-14T10:01:00'):
            payload = self.changed()
            payload['configuracao']['ultima_atualizacao'] = time
            with self.subTest(time=time), self.assertRaises(repository.RegionalStructureError):
                self.repo.save(payload, expected_revision=1)
            self.assertEqual(self.db.state, before)

    def test_existing_matching_marker_still_requires_projection_readback(self):
        snapshot = servers.prepare_server_snapshot(sample())
        self.db.state['marker'] = (snapshot.published_at, snapshot.digest)
        self.db.bad_counts = True
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.state['aggregate'])

    def test_explicit_removal_can_project_no_regionals_without_deleting_history(self):
        self.repo.initialize(sample())
        empty = {'regionais': {}, 'configuracao': self.changed()['configuracao']}
        self.repo.save(empty, expected_revision=1)
        self.assertEqual(self.db.state['aggregate'][2], empty)
        self.assertEqual(self.db.state['regionals'], [])
        self.assertEqual(self.db.state['servers'], [])
        self.assertFalse(any('DELETE' in sql or 'TRUNCATE' in sql for sql in self.db.calls))

    def test_invalid_projection_never_opens_transaction(self):
        for change in ('missing_date', 'invalid_address', 'missing_server_name'):
            payload = sample()
            if change == 'missing_date':
                payload['configuracao'].pop('ultima_atualizacao')
            elif change == 'invalid_address':
                payload['regionais']['REG_TESTE']['servidores'][0]['ip'] = 'invalid'
            else:
                payload['regionais']['REG_TESTE']['servidores'][0].pop('nome')
            with self.subTest(change=change), self.assertRaises(repository.RegionalStructureError) as error:
                self.repo.initialize(payload)
            self.assertEqual(error.exception.code, 'dados_invalidos')
        self.assertEqual(self.db.calls, [])


if __name__ == '__main__':
    unittest.main()
