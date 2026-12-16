"""Real repository and normalized SQL writer, synthetic transaction model only."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import unittest

from services.firewall_observation_repository import FirewallObservationRepository, FirewallObservationError
from services import firewall_observation_write_guard as guard
from services.operational_postgres import write_snapshot, prepare_snapshot
from tests.unit.firewall_observation_repository_test import Model, Cursor, sample


class ProjectionCursor(Cursor):
    def execute(self, sql, params=None):
        if sql.startswith('LOCK TABLE'):
            self.model.sql.append(sql)
            return
        if 'FROM operacional.sincronizacoes WHERE' in sql:
            self.result = self.projection.get('marker')
        elif sql.startswith('INSERT INTO operacional.regionais'):
            return
        elif sql.startswith('UPDATE operacional.firewalls SET presente'):
            self.projection['firewalls'] = []
        elif sql.startswith('UPDATE operacional.licencas_firewall SET presente'):
            self.projection['licenses'] = []
        elif sql.startswith('INSERT INTO operacional.firewalls'):
            self.projection['firewalls'].append(deepcopy(params))
            self.result = (42,)
        elif sql.startswith('INSERT INTO operacional.licencas_firewall'):
            self.projection['licenses'].append(deepcopy(params))
            if self.model.fail_license:
                raise RuntimeError('PRIVATE_DRIVER_DETAIL')
        elif 'SELECT count(*) FROM operacional.firewalls WHERE' in sql:
            self.result = (len(self.projection['firewalls']), len(self.projection['licenses']))
            if self.model.bad_counts:
                self.result = (999, 999)
        elif sql.startswith('INSERT INTO operacional.sincronizacoes'):
            self.projection['marker'] = tuple(params)
        elif sql == guard.TABLE_SQL:
            self.result = (True,)
        elif sql == guard.PRIMARY_SQL:
            self.result = (self.row is not None,)
        else:
            return super().execute(sql, params)
        self.model.sql.append(sql)


class ProjectionModel(Model):
    def __init__(self):
        super().__init__()
        self.projection = {'firewalls': [], 'licenses': [], 'marker': None}
        self.fail_license = self.bad_counts = False

    @contextmanager
    def connection(self, *, read_only):
        cursor = ProjectionCursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT_DETAIL')
        self.row, self.projection = deepcopy(cursor.row), deepcopy(cursor.projection)


class FirewallAtomicProjectionTest(unittest.TestCase):
    def setUp(self):
        self.db = ProjectionModel()
        self.repo = FirewallObservationRepository(connection_factory=self.db.connection)

    def test_report_projection_and_marker_share_commit_with_previous_license_evidence(self):
        self.repo.initialize(sample())
        self.assertEqual(len(self.db.projection['firewalls']), 1)
        license = self.db.projection['licenses'][0]
        self.assertEqual(license[5].timestamp(), 1780000000)
        self.assertTrue(license[12])  # previous data flag
        self.assertEqual(license[8], license[13])  # collection is previous valid time
        self.assertEqual(self.db.row[2], sample())  # raw dates untouched
        self.assertLess(self.db.sql.index(guard.LOCK_SQL), next(
            i for i, sql in enumerate(self.db.sql) if sql.startswith('LOCK TABLE')))

    def test_license_count_and_commit_failures_roll_back_both_representations(self):
        self.repo.initialize(sample())
        original = deepcopy((self.db.row, self.db.projection))
        for flag in ('fail_license', 'bad_counts', 'fail_commit'):
            setattr(self.db, flag, True)
            payload = sample()
            payload['atualizado_em'] = '2026-12-15T17:00:00'
            payload['firewalls_por_regional']['REG_TEST'][0]['licencas'][0]['expiracao'] = 2000000000
            with self.assertRaises(FirewallObservationError):
                self.repo.save(payload, expected_revision=1)
            self.assertEqual((self.db.row, self.db.projection), original)
            setattr(self.db, flag, False)

    def test_older_projection_never_commits_a_new_raw_authority(self):
        self.db.projection['marker'] = (datetime(2030, 1, 1, tzinfo=timezone.utc), 'newer')
        with self.assertRaises(FirewallObservationError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)

    def test_legacy_writer_is_blocked_after_authority_initialization(self):
        self.repo.initialize(sample())
        original = deepcopy(self.db.projection)
        with self.assertRaises(guard.FirewallWriteBlocked):
            with self.db.connection(read_only=False) as connection:
                write_snapshot(connection, prepare_snapshot(sample()))
        self.assertEqual(self.db.projection, original)
        from scripts.database.import_firewall_cache import write_empty_database
        with self.assertRaises(guard.FirewallWriteBlocked):
            with self.db.connection(read_only=False) as connection:
                write_empty_database(connection, None)

    def test_legacy_writer_remains_available_before_initialization(self):
        with self.db.connection(read_only=False) as connection:
            self.assertEqual(write_snapshot(connection, prepare_snapshot(sample())), 'sincronizado')
        self.assertIsNone(self.db.row)
        self.assertEqual(len(self.db.projection['licenses']), 1)

    def test_uncertain_authority_or_isolation_blocks_legacy_writes(self):
        class BadCursor:
            def __init__(self, values):
                self.values = iter(values)
            def execute(self, *args):
                pass
            def fetchone(self):
                return next(self.values)
        for rows in ([('repeatable read',)], [('read committed',), None],
                     [('read committed',), (True,), (True,)],
                     [('read committed',), (True,), None]):
            with self.assertRaises(guard.FirewallWriteBlocked):
                guard.require_legacy_firewall_writer(BadCursor(rows))
