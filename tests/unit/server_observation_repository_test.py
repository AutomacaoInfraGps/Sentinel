from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import server_observation_repository as repository
from services import server_observation_projection as projection

TARGET = ('REG_TEST', 'PRIVATE_A', '192.0.2.10')
SECOND = ('REG_TEST', 'PRIVATE_B', '192.0.2.20')
NOW = datetime.now(timezone.utc)


def sample(seconds=20, *, online=True):
    stamp = (NOW - timedelta(seconds=seconds)).isoformat()
    return {'tentativa_em': stamp, 'coletado_em': stamp, 'ultima_verificacao': stamp,
            'coleta_status_confirmada': True, 'coleta_status_origem': 'icmp_ping',
            'status': 'online' if online else 'offline', 'tempo_resposta': 0.2,
            'erro': None if online else 'PRIVATE_TIMEOUT', 'erro_coleta_codigo': None}


def payload():
    return {repository._name(target[2]): sample() for target in (TARGET, SECOND)}


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.catalog = (1, 9, {'regionais': {'REG_TEST': {'servidores': [
            {'id': target[1], 'ip': target[2]} for target in (TARGET, SECOND)]}}})
        self.sql, self.calls = [], []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = False
        self.corrupt_return = False
        self.projection = [(*row, True) for row in projection.rows_for([TARGET, SECOND], payload(), NOW)]
        self.marker = None
        self.fail_projection = False
        self.corrupt_projection = False

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT_DETAIL')
        self.row = deepcopy(cursor.row)
        self.projection = deepcopy(cursor.projection)
        self.marker = deepcopy(cursor.marker)


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only = model, read_only
        self.row, self.result = deepcopy(model.row), None
        self.projection = deepcopy(model.projection)
        self.marker = deepcopy(model.marker)
        self.many = []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=None):
        self.model.sql.append(sql)
        if sql.startswith('SET ') or sql.startswith('SELECT pg_catalog.pg_advisory_xact_lock'):
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
        elif sql.startswith('SELECT pg_catalog.current_setting'):
            self.result = ('read committed',)
        elif sql.startswith('SELECT pg_catalog.pg_try_advisory_xact_lock'):
            self.result = (True,)
        elif sql == repository.CATALOG_SQL:
            self.result = deepcopy(self.model.catalog)
        elif sql in (repository.READ_SQL, repository.READ_SQL + ' FOR UPDATE'):
            self.result = deepcopy(self.row)
        elif sql == projection.REGIONS_SQL:
            self.many = [(code,) for code in self.model.catalog[2]['regionais']]
        elif sql == projection.SERVERS_SQL:
            self.many = [(code, server['id'], server['ip'], server.get('ativo'), True)
                         for code, region in self.model.catalog[2]['regionais'].items()
                         for server in region['servidores']]
        elif sql == projection.ROWS_SQL:
            self.many = deepcopy(self.projection)
            if self.model.corrupt_projection and self.marker is not None:
                self.many = []
        elif sql.startswith('SELECT id,versao FROM operacional.fontes_conectividade_servidores'):
            self.result = (projection.SOURCE, 1)
        elif sql.startswith('UPDATE operacional.conectividade_servidores SET presente_na_captura=false'):
            self.projection = [(*row[:-1], False) if row[:3] == params else row for row in self.projection]
        elif sql.startswith('INSERT INTO operacional.conectividade_servidores'):
            if self.model.fail_projection:
                raise RuntimeError('PRIVATE_SQL_DETAIL')
            if any(row[:3] != params[:3] and row[3] == params[3] and row[-1] for row in self.projection):
                raise AssertionError('Duplicate current IP')
            self.projection = [row for row in self.projection if row[:3] != params[:3]] + [(*params, True)]
        elif sql.startswith('INSERT INTO operacional.sincronizacoes_conectividade_servidores'):
            if self.model.fail_projection:
                raise RuntimeError('PRIVATE_SQL_DETAIL')
            self.marker = deepcopy(params)
        else:
            if self.read_only:
                raise AssertionError('Write in read-only transaction')
            if sql.startswith('INSERT INTO operacional.server_observation_runtime'):
                if self.row is not None:
                    raise Duplicate('PRIVATE_DUPLICATE')
                self.row = (1, 1, json.loads(params[0]))
            elif sql.startswith('UPDATE operacional.server_observation_runtime'):
                if self.row is None or self.row[1] != params[1]:
                    self.result = None
                    return
                self.row = (1, self.row[1] + 1, json.loads(params[0]))
            else:
                raise AssertionError('Unexpected SQL')
            self.result = (1, 1, {}) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.many


class ServerObservationRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.ServerObservationRepository(connection_factory=self.db.connection)

    def initialize(self, data=None, **kwargs):
        return self.repo.initialize(payload() if data is None else data,
                                    expected_catalog_revision=9, verify_source=lambda: True, **kwargs)

    def publish(self, target=TARGET, observation=None, previous=None, revision=9):
        return self.repo.publish(target, sample(10) if observation is None else observation,
                                 expected_previous=sample() if previous is None else previous,
                                 expected_catalog_revision=revision)

    def test_roundtrip_is_private_deep_copied_and_read_only(self):
        data = payload()
        saved = self.initialize(data)
        data.clear()
        saved.payload.clear()
        result = self.repo.read()
        self.assertEqual(result.payload, payload())
        self.assertEqual(self.db.calls, [False, True])
        self.assertNotIn('PRIVATE', '\n'.join(self.db.sql))

    def test_disjoint_probes_merge_but_stale_same_target_is_rejected(self):
        self.initialize()
        first = self.publish()
        self.assertEqual(first.revision, 2)
        second = self.publish(SECOND, sample(5, online=False))
        self.assertEqual(second.revision, 3)
        self.assertEqual(second.payload[repository._name(TARGET[2])], sample(10))
        self.assertEqual(second.payload[repository._name(SECOND[2])], sample(5, online=False))
        with self.assertRaises(repository.ServerObservationError):
            self.publish(observation=sample(1))
        self.assertEqual(self.repo.read().revision, 3)

    def test_inconclusive_preserves_last_confirmed_state_without_inventing_offline(self):
        self.initialize()
        inconclusive = sample()
        inconclusive.update(tentativa_em=sample(5)['tentativa_em'], coletado_em=None,
                            coleta_status_confirmada=False, erro_coleta_codigo='erro_execucao_ping')
        result = self.publish(observation=inconclusive)
        observation = result.payload[repository._name(TARGET[2])]
        for key in repository.PRESERVED:
            self.assertEqual(observation[key], sample()[key])
        self.assertFalse(observation['coleta_status_confirmada'])
        self.assertIsNone(observation['coletado_em'])
        bad = deepcopy(inconclusive)
        bad.update(tentativa_em=sample(1)['tentativa_em'], status='offline')
        with self.assertRaises(repository.ServerObservationError):
            self.publish(observation=bad, previous=inconclusive)

    def test_catalog_change_ip_or_inactive_target_prevents_publication_and_initialization(self):
        self.initialize()
        before = deepcopy(self.db.row)
        for target, revision in ((TARGET, 8), (('REG_TEST', 'OTHER', TARGET[2]), 9),
                                 (('REG_TEST', TARGET[1], '192.0.2.30'), 9)):
            with self.assertRaises(repository.ServerObservationError):
                self.publish(target=target, revision=revision)
            self.assertEqual(self.db.row, before)
        self.db.catalog[2]['regionais']['REG_TEST']['servidores'][0]['ativo'] = False
        with self.assertRaises(repository.ServerObservationError):
            self.publish()
        self.assertEqual(self.db.row, before)
        self.db.row = None
        with self.assertRaises(repository.ServerObservationError):
            self.initialize()
        self.assertIsNone(self.db.row)

    def test_equal_reused_attempt_is_noop_but_equal_conflicting_or_older_attempt_is_rejected(self):
        self.initialize()
        self.assertEqual(self.publish(observation=sample()).revision, 1)
        for observation in (sample(20, online=False), sample(30), sample(25)):
            with self.assertRaises(repository.ServerObservationError):
                self.publish(observation=observation)
        self.assertEqual(self.repo.read().revision, 1)

    def test_same_confirmation_cannot_change_result_and_first_inconclusive_invents_no_previous_state(self):
        self.initialize()
        conflicting = sample(20, online=False)
        conflicting['tentativa_em'] = sample(1)['tentativa_em']
        with self.assertRaises(repository.ServerObservationError):
            self.publish(observation=conflicting)
        # A newly registered address has no observation to preserve yet.
        self.db.catalog[2]['regionais']['REG_TEST']['servidores'].append({'id': 'NEW', 'ip': '192.0.2.30'})
        first = {'tentativa_em': sample(1)['tentativa_em'], 'coletado_em': None,
                 'coleta_status_confirmada': False, 'coleta_status_origem': 'icmp_ping',
                 'erro_coleta_codigo': 'erro_execucao_ping'}
        saved = self.repo.publish(('REG_TEST', 'NEW', '192.0.2.30'), first,
                                  expected_previous=None, expected_catalog_revision=9)
        self.assertEqual(saved.payload[repository._name('192.0.2.30')], first)

    def test_initialization_requires_exact_target_set_source_proof_and_empty_authority(self):
        for data in ({}, {repository._name(TARGET[2]): sample()},
                     {**payload(), repository._name('192.0.2.30'): sample()}):
            with self.assertRaises(repository.ServerObservationError):
                self.initialize(data)
            self.assertIsNone(self.db.row)
        for result in (False, None, 1):
            with self.assertRaises(repository.ServerObservationError):
                self.repo.initialize(payload(), expected_catalog_revision=9, verify_source=lambda: result)
            self.assertIsNone(self.db.row)
        self.initialize()
        before = deepcopy(self.db.row)
        with self.assertRaises(repository.ServerObservationError):
            self.initialize()
        self.assertEqual(self.db.row, before)

    def test_failures_roll_back_and_hide_driver_details(self):
        self.initialize()
        original = deepcopy(self.db.row)
        for field in ('fail_commit', 'corrupt_return'):
            setattr(self.db, field, True)
            with self.assertRaises(repository.ServerObservationError) as error:
                self.publish()
            self.assertNotIn('PRIVATE', str(error.exception))
            self.assertEqual(self.db.row, original)
            setattr(self.db, field, False)

    def test_invalid_input_and_runtime_guard_precede_credential_access(self):
        bad = sample()
        bad['coleta_status_confirmada'] = 'true'
        with self.assertRaises(repository.ServerObservationError):
            self.initialize({repository._name(TARGET[2]): bad})
        self.assertEqual(self.db.calls, [])
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.ServerObservationError):
                    repository.ServerObservationRepository().read()
                connect.assert_not_called()

    def test_identity_is_checked_and_regional_lock_precedes_catalog_and_observation_locks(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.ServerObservationError):
            self.initialize()
        self.assertIsNone(self.db.row)
        self.db.identity = ('sentinel', 'sentinel_collector', 5433)
        self.initialize()
        self.db.sql.clear()
        self.publish()
        lock = next(i for i, sql in enumerate(self.db.sql) if 'pg_advisory_xact_lock' in sql)
        catalog = self.db.sql.index(repository.CATALOG_SQL)
        observation = self.db.sql.index(repository.READ_SQL + ' FOR UPDATE')
        self.assertLess(lock, catalog)
        self.assertLess(catalog, observation)

    def test_sql_ddl_is_private_and_does_not_activate_or_modify_existing_projections(self):
        ddl = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/047_server_observation_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        self.assertIn('GRANT UPDATE (observacoes,revisao,atualizado_em)', ddl)
        self.assertIn("inet_server_port() IS DISTINCT FROM 5433", ddl)
        self.assertNotIn('DROP ', ddl)
        self.assertNotIn('ALTER TABLE', ddl)
