from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import firewall_observation_repository as repository


def sample():
    return {'success': True, 'atualizado_em': '2026-12-15T16:00:00',
            'total_firewalls': 1, 'firewalls_por_regional': {'REG_TEST': [{
                'codigo_regional': 'REG_TEST', 'nome': 'PRIVATE_DEVICE', 'serial': 'PRIVATE_SERIAL',
                'ip': '192.0.2.1', 'conn_status': 1, 'dev_status': 0,
                'status': 'ready', 'status_disponibilidade': 'unknown', 'em_manutencao': False,
                'ultima_verificacao': '2026-12-15T16:00:00',
                'ultima_verificacao_formatada': {'completa': 'PRIVATE_DATE', 'data': '15/12/2026', 'hora': '16:00'},
                'firmware_update': {'state': 'unknown', 'stale': True, 'update_kind': None,
                                    'url': 'https://docs.fortinet.com/PRIVATE_PATH'},
                'licencas': [{'nome': 'forticare', 'expiracao': 1780000000.0, 'dias_restantes': 0,
                              'status': 'indisponivel', 'status_indisponivel': True,
                              'dados_anteriores': True, 'ultima_coleta_valida': '2026-12-14T08:00:00',
                              'motivo': 'PRIVATE_REASON'}]}]}}


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.projection = None
        self.fail_projection = False
        self.sql = []
        self.calls = []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = False
        self.corrupt_return = False
        self.lock_available = True
        self.stored_at = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_DETAIL')
        self.row = deepcopy(cursor.row)
        self.projection = deepcopy(cursor.projection)

    def project(self, cursor, payload):
        cursor.projection = deepcopy(payload)
        if self.fail_projection:
            raise RuntimeError('PRIVATE_PROJECTION_FAILURE')


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only = model, read_only
        self.row, self.result = deepcopy(model.row), None
        self.projection = deepcopy(model.projection)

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
        if sql.startswith("SELECT pg_catalog.current_setting('transaction_isolation')"):
            self.result = ('read committed',)
            return
        if sql.startswith('SELECT pg_catalog.pg_advisory_xact_lock'):
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql.startswith('SELECT pg_try_advisory_xact_lock'):
            self.result = (self.model.lock_available,)
            return
        if sql == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if sql == repository.PUBLISHED_SQL:
            self.result = (*deepcopy(self.row), self.model.stored_at) if self.row is not None else None
            return
        if self.read_only:
            raise AssertionError('Write during read')
        if sql.startswith('INSERT INTO operacional.firewall_observation_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_DEVICE')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE operacional.firewall_observation_runtime'):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, self.row[1], {'dispositivos': {}}) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result


class FirewallObservationRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.enterContext(patch.object(repository, '_project_normalized', side_effect=self.db.project))
        self.repo = repository.FirewallObservationRepository(connection_factory=self.db.connection)

    def test_projection_and_report_commit_and_roll_back_together(self):
        self.repo.initialize(sample())
        self.assertEqual(self.db.projection, self.db.row[2])
        original = deepcopy(self.db.row)
        self.db.fail_projection = True
        with self.assertRaises(repository.FirewallObservationError):
            self.repo.save({'firewalls_por_regional': {}}, expected_revision=1)
        self.assertEqual(self.db.row, original)
        self.assertEqual(self.db.projection, original[2])

    def test_full_round_trip_preserves_previous_license_values_firmware_maintenance_and_dates(self):
        payload = sample()
        payload['firewalls_por_regional']['REG_TEST'][0]['licencas'].append({'nome': 'forticare', 'expiracao': None})
        snapshot = self.repo.initialize(payload)
        self.assertEqual(self.repo.read().payload, payload)
        self.assertNotIn('PRIVATE', repr(snapshot))
        payload['firewalls_por_regional'].clear()
        snapshot.payload.clear()
        self.assertEqual(len(self.repo.read().payload['firewalls_por_regional']['REG_TEST'][0]['licencas']), 2)

    def test_missing_authority_is_not_confirmed_empty(self):
        with self.assertRaises(repository.FirewallObservationError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.repo.initialize({'firewalls_por_regional': {}})
        self.assertEqual(self.repo.read().payload, {'firewalls_por_regional': {}})

    def test_duplicate_initialization_and_stale_revision_preserve_latest_report(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.FirewallObservationError):
            self.repo.initialize(sample())
        first, second = self.repo.read(), self.repo.read()
        first.payload['total_firewalls'] = 99
        self.repo.save(first.payload, expected_revision=first.revision)
        with self.assertRaises(repository.FirewallObservationError):
            self.repo.save(second.payload, expected_revision=second.revision)
        self.assertEqual(self.repo.read().payload['total_firewalls'], 99)

    def test_commit_or_return_failure_never_confirms_success(self):
        self.repo.initialize(sample())
        for flag in ('fail_commit', 'corrupt_return'):
            setattr(self.db, flag, True)
            with self.assertRaises(repository.FirewallObservationError) as error:
                self.repo.save({'firewalls_por_regional': {}}, expected_revision=1)
            self.assertNotIn('PRIVATE', str(error.exception))
            self.assertEqual(self.db.row, (1, 1, sample()))
            setattr(self.db, flag, False)

    def test_changed_source_rolls_back_initialization(self):
        for callback in (lambda: False, lambda: (_ for _ in ()).throw(RuntimeError('PRIVATE'))):
            with self.assertRaises(repository.FirewallObservationError):
                self.repo.initialize(sample(), verify_source=callback)
            self.assertIsNone(self.db.row)

    def test_unknown_or_secret_fields_bad_types_duplicates_and_wrong_parent_are_rejected(self):
        invalid = [None, [], {}, {'firewalls_por_regional': []}]
        for target, field, value in (
                ('root', 'password', 'PRIVATE'), ('device', 'credential_ref', 'PRIVATE'),
                ('license', 'private_key', 'PRIVATE'), ('firmware', 'token', 'PRIVATE'),
                ('device', 'codigo_regional', 'OTHER'), ('device', 'serial', None),
                ('device', 'licencas', {}), ('device', 'em_manutencao', 1),
                ('license', 'expiracao', True), ('license', 'expiracao', float('nan')),
                ('license', 'dias_restantes', True), ('license', 'dados_anteriores', 'yes'),
                ('device', 'nome', '\ud800'), ('device', 'nome', 'A\x00B'),
                ('root', 'total_firewalls', True), ('firmware', 'stale', 1)):
            payload = sample()
            device = payload['firewalls_por_regional']['REG_TEST'][0]
            record = {'root': payload, 'device': device, 'license': device['licencas'][0],
                      'firmware': device['firmware_update']}[target]
            record[field] = value
            invalid.append(payload)
        for url in ('javascript:PRIVATE', 'https://PRIVATE@docs.fortinet.com/',
                    'https://docs.fortinet.com/?token=PRIVATE', 'https://other.test/PRIVATE'):
            payload = sample()
            payload['firewalls_por_regional']['REG_TEST'][0]['firmware_update']['url'] = url
            invalid.append(payload)
        payload = sample()
        payload['firewalls_por_regional']['REG_TEST'].append(deepcopy(payload['firewalls_por_regional']['REG_TEST'][0]))
        invalid.append(payload)
        for payload in invalid:
            with self.subTest(kind=type(payload).__name__), self.assertRaises(repository.FirewallObservationError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_revision_and_size_fail_before_connect(self):
        for revision in (None, True, 0, -1, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.FirewallObservationError):
                self.repo.save(sample(), expected_revision=revision)
        payload = sample()
        payload['firewalls_por_regional']['REG_TEST'][0]['licencas'] = [
            {'nome': 'forticare', 'motivo': 'x' * 16000}] * 1100
        with self.assertRaises(repository.FirewallObservationError):
            self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_aware_persistence_time_does_not_replace_naive_collection_time(self):
        self.repo.initialize(sample())
        snapshot = self.repo.read_published()
        self.assertEqual(snapshot.stored_at, self.db.stored_at)
        self.assertEqual(snapshot.payload['atualizado_em'], sample()['atualizado_em'])
        self.db.stored_at = datetime(2026, 12, 15)
        with self.assertRaises(repository.FirewallObservationError):
            self.repo.read_published()

    def test_runtime_and_identity_guards_before_real_credentials_or_writes(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.FirewallObservationError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.FirewallObservationError):
                    repository.FirewallObservationRepository().read()
                connect.assert_not_called()

    def test_schema_is_private_and_does_not_modify_existing_inventory(self):
        ddl = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/045_firewall_observation_repository.sql').read_text(encoding='utf-8')
        self.assertIn("relatorio ? 'firewalls_por_regional'", ddl)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'CREATE ROLE', 'UPDATE operacional.'):
            self.assertNotIn(forbidden, ddl)


if __name__ == '__main__':
    unittest.main()
