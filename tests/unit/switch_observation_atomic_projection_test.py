from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import unittest

from services import switch_observation_repository as repository
from services import switch_observation_write_guard as guard
from services.regional_structure_repository import READ_SQL as REGIONAL_SQL
from services.operational_switch_postgres import write_switch_snapshot, prepare_switch_snapshot
from tests.unit.switch_observation_repository_test import Model, Cursor
from tests.unit.switch_observation_source_test import sample


REGIONS = {'regionais': {'REG_TEST': {'nome': 'Regional Test'}}}


class ProjectionCursor(Cursor):
    def __init__(self, model, read_only):
        super().__init__(model, read_only)
        self.normalized = deepcopy(model.normalized)
        self.marker = deepcopy(model.marker)
        self.rows = []

    def execute(self, sql, params=None):
        if sql == REGIONAL_SQL:
            self.result = (1, 1, REGIONS)
        elif sql == guard.TABLE_SQL:
            self.result = (True,)
        elif sql == guard.PRIMARY_SQL:
            self.result = (self.row is not None,)
        elif sql.startswith('LOCK TABLE'):
            pass
        elif sql.startswith('SELECT publicado_em'):
            self.result = self.marker
        elif sql.startswith('SELECT codigo'):
            self.rows = [('REG_TEST',)]
        elif sql.startswith('UPDATE operacional.switches SET presente'):
            self.normalized = []
        elif sql.startswith('INSERT INTO operacional.switches'):
            self.normalized = [row for row in self.normalized if row[:2] != tuple(params[1:3])]
            self.normalized.append(tuple(params[1:]))
            if self.model.fail_projection:
                raise RuntimeError('PRIVATE_SQL_DETAIL')
        elif 'unnest(' in sql:
            self.result = (sum(row[:2] in set(zip(params[1], params[2])) for row in self.normalized),)
        elif sql.startswith('SELECT count(*)'):
            self.result = (len(self.normalized), 0)
        elif sql.startswith('INSERT INTO operacional.sincronizacoes_switches'):
            self.marker = (params[1], params[2])
        elif sql.startswith('SELECT tipo_origem,id_origem,nome'):
            self.rows = deepcopy(self.normalized)
            if self.model.corrupt_projection:
                self.rows = []
        elif sql.startswith('SELECT tipo_origem,id_origem,codigo_regional'):
            self.rows = [(row[0], row[1], row[5]) for row in self.normalized]
        else:
            return super().execute(sql, params)
        self.model.sql.append(sql)

    def fetchall(self):
        return self.rows


class ProjectionModel(Model):
    def __init__(self):
        super().__init__()
        self.normalized, self.marker = [], None
        self.fail_projection = self.corrupt_projection = False

    @contextmanager
    def connection(self, *, read_only):
        cursor = ProjectionCursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT')
        self.row, self.normalized, self.marker = deepcopy((cursor.row, cursor.normalized, cursor.marker))


class SwitchAtomicProjectionTest(unittest.TestCase):
    def setUp(self):
        self.db = ProjectionModel()
        self.repo = repository.SwitchObservationRepository(connection_factory=self.db.connection)
        self.payload = sample()
        self.payload['PRIVATE_HOST']['regional'] = 'REG_TEST'

    def test_raw_text_and_normalized_observation_and_marker_share_one_commit(self):
        self.repo.initialize(self.payload)
        self.assertEqual(self.db.row[2], self.payload)
        row = self.db.normalized[0]
        self.assertEqual(row[:2], ('zabbix', '12345'))
        self.assertEqual(row[5], 'REG_TEST')
        self.assertEqual(row[16].hour, 12)  # existing explicit normalization timezone
        self.assertEqual(row[22], 2)
        self.assertIsNotNone(self.db.marker)
        self.assertLess(self.db.sql.index(guard.LOCK_SQL), next(
            i for i, sql in enumerate(self.db.sql) if sql.startswith('LOCK TABLE')))

    def test_sql_error_mismatch_and_commit_error_roll_back_both_representations(self):
        self.repo.initialize(self.payload)
        original = deepcopy((self.db.row, self.db.normalized, self.db.marker))
        for flag in ('fail_projection', 'corrupt_projection', 'fail_commit'):
            setattr(self.db, flag, True)
            changed = deepcopy(self.payload['PRIVATE_HOST'])
            changed['status'] = 'offline'
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.publish({'PRIVATE_HOST': changed}, expected_revision=1, full_inventory=True)
            self.assertEqual((self.db.row, self.db.normalized, self.db.marker), original)
            setattr(self.db, flag, False)

    def test_shadow_and_bootstrap_writers_refuse_initialized_authority(self):
        self.repo.initialize(self.payload)
        snapshot = prepare_switch_snapshot(self.payload, REGIONS, datetime.now(timezone.utc), True)
        with self.assertRaises(guard.SwitchWriteBlocked):
            with self.db.connection(read_only=False) as connection:
                write_switch_snapshot(connection, snapshot)
        from scripts.database.import_switch_catalog import write_switch_catalog
        with self.assertRaises(guard.SwitchWriteBlocked):
            with self.db.connection(read_only=False) as connection:
                write_switch_catalog(connection, None)

    def test_partial_projection_writes_only_target_and_checks_complete_result(self):
        second = deepcopy(self.payload['PRIVATE_HOST'])
        second['hostid'] = '999'
        self.payload['SECOND'] = second
        self.repo.initialize(self.payload)
        self.db.sql.clear()
        changed = deepcopy(self.payload['PRIVATE_HOST'])
        changed['status'] = 'offline'
        self.repo.publish_partial({'PRIVATE_HOST': changed}, expected_payload=self.payload)
        self.assertEqual(sum(sql.startswith('INSERT INTO operacional.switches') for sql in self.db.sql), 1)
        self.assertFalse(any(sql.startswith('UPDATE operacional.switches SET presente') for sql in self.db.sql))
        self.assertEqual(len(self.db.normalized), 2)
        snapshot, bindings = self.repo.read_projection()
        self.assertEqual(snapshot.revision, 2)
        self.assertEqual(bindings, {('zabbix', '12345'): 'REG_TEST', ('zabbix', '999'): 'REG_TEST'})

    def test_local_create_remove_and_recreate_preserve_native_inventory_without_old_status(self):
        self.repo.initialize(self.payload)
        local = {'local_only': True, 'hostid': None, 'regional': 'REG_TEST',
                 'status': 'desconhecido', 'ultima_verificacao': None}
        self.repo.create_local('LOCAL', local, expected_revision=1)
        self.assertEqual(len(self.db.normalized), 2)
        self.assertEqual(self.db.row[2]['LOCAL'], local)
        self.repo.remove_local('LOCAL', expected_revision=2)
        self.assertEqual(len(self.db.normalized), 1)
        self.repo.create_local('LOCAL', local, expected_revision=3)
        self.assertEqual(len(self.db.normalized), 2)
        insertion = [sql for sql in self.db.sql if sql.startswith('INSERT INTO operacional.switches')][-1]
        self.assertIn("EXCLUDED.tipo_origem='local' AND EXCLUDED.ultima_verificacao IS NULL", insertion)

    def test_last_local_removal_confirms_empty_authority_without_deleting_history(self):
        self.repo.initialize({'LOCAL': {'local_only': True, 'regional': 'REG_TEST', 'status': 'unknown'}})
        self.repo.remove_local('LOCAL', expected_revision=1)
        self.assertEqual(self.db.row[2], {})
        self.assertEqual(self.db.normalized, [])
        self.assertFalse(any(sql.startswith('DELETE ') for sql in self.db.sql))
