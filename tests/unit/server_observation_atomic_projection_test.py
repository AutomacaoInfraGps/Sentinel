from copy import deepcopy
from datetime import datetime, timezone
import unittest

from services import server_observation_repository as repository
from services import server_observation_projection as projection
from tests.unit.server_observation_repository_test import Model, TARGET, SECOND, sample, payload


class ServerObservationAtomicProjectionTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.ServerObservationRepository(connection_factory=self.db.connection)

    def initialize(self):
        return self.repo.initialize(payload(), expected_catalog_revision=9, verify_source=lambda: True)

    def test_raw_evidence_and_projection_advance_together_and_only_changed_target_is_upserted(self):
        self.initialize()
        self.db.sql.clear()
        result = self.repo.publish(TARGET, sample(5, online=False), expected_previous=sample(), expected_catalog_revision=9)
        self.assertEqual(result.revision, 2)
        rows = {row[2]: row for row in self.db.projection}
        self.assertEqual(rows[TARGET[1]][7], 'offline')
        self.assertEqual(rows[SECOND[1]][7], 'online')
        self.assertEqual(rows[TARGET[1]][8], datetime.fromisoformat(sample(5)['ultima_verificacao']))
        self.assertEqual(self.db.marker[-1], 2)
        writes = [sql for sql in self.db.sql if sql.startswith('INSERT INTO operacional.conectividade_servidores')]
        self.assertEqual(len(writes), 1)

    def test_projection_write_or_readback_failure_rolls_back_raw_rows_and_marker(self):
        self.initialize()
        before = deepcopy((self.db.row, self.db.projection, self.db.marker))
        for field in ('fail_projection', 'corrupt_projection'):
            setattr(self.db, field, True)
            with self.assertRaises(repository.ServerObservationError):
                self.repo.publish(TARGET, sample(5), expected_previous=sample(), expected_catalog_revision=9)
            self.assertEqual((self.db.row, self.db.projection, self.db.marker), before)
            setattr(self.db, field, False)

    def test_newer_mirror_prevents_loading_old_native_evidence(self):
        self.db.projection = [(*row, True) for row in projection.rows_for([TARGET, SECOND],
            {repository._name(TARGET[2]): sample(5), repository._name(SECOND[2]): sample()}, datetime.now(timezone.utc))]
        before = deepcopy(self.db.projection)
        with self.assertRaises(repository.ServerObservationError):
            self.initialize()
        self.assertIsNone(self.db.row)
        self.assertEqual(self.db.projection, before)

    def test_changed_ip_first_inconclusive_has_no_inherited_old_address_result(self):
        self.initialize()
        self.db.catalog[2]['regionais']['REG_TEST']['servidores'][0]['ip'] = '192.0.2.30'
        first = {'tentativa_em': sample(1)['tentativa_em'], 'coletado_em': None,
                 'coleta_status_confirmada': False, 'coleta_status_origem': 'icmp_ping',
                 'erro_coleta_codigo': 'erro_execucao_ping'}
        result = self.repo.publish((TARGET[0], TARGET[1], '192.0.2.30'), first,
                                  expected_previous=None, expected_catalog_revision=9)
        row = next(row for row in self.db.projection if row[2] == TARGET[1])
        self.assertEqual(row[3], '192.0.2.30')
        self.assertFalse(row[6])
        self.assertEqual(row[7:10], (None, None, None))
        self.assertEqual(result.payload[repository._name(TARGET[2])], sample())

    def test_retired_targets_keep_history_without_remaining_in_current_projection(self):
        self.initialize()
        self.db.catalog[2]['regionais']['REG_TEST']['servidores'][1]['ativo'] = False
        result = self.repo.publish(TARGET, sample(5), expected_previous=sample(), expected_catalog_revision=9)
        old = next(row for row in self.db.projection if row[2] == SECOND[1])
        self.assertFalse(old[-1])
        self.assertEqual(old[7], 'online')
        self.assertIn(repository._name(SECOND[2]), result.payload)

    def test_changed_ips_release_unique_current_bindings_before_reassignment(self):
        self.initialize()
        servers = self.db.catalog[2]['regionais']['REG_TEST']['servidores']
        servers[0]['ip'], servers[1]['ip'] = servers[1]['ip'], servers[0]['ip']
        new_target = (TARGET[0], TARGET[1], SECOND[2])
        self.repo.publish(new_target, sample(5), expected_previous=sample(), expected_catalog_revision=9)
        active = [row for row in self.db.projection if row[-1]]
        self.assertEqual(len(active), 2)
        self.assertEqual(len({row[3] for row in active}), 2)
        self.assertEqual(next(row[3] for row in active if row[2] == TARGET[1]), SECOND[2])

    def test_read_bound_uses_read_only_current_catalog_and_handles_confirmed_empty_targets(self):
        self.initialize()
        snapshot, revision, targets = self.repo.read_bound()
        self.assertEqual(snapshot.payload, payload())
        self.assertEqual(revision, 9)
        self.assertEqual(targets, [TARGET, SECOND])
        self.assertTrue(self.db.calls[-1])
        self.db.catalog[2]['regionais']['REG_TEST']['servidores'] = []
        self.assertEqual(self.repo.read_bound()[2], [])
