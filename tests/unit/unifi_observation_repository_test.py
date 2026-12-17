from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import unittest
from unittest.mock import patch

from services import unifi_observation_repository as repository
from tests.unit.unifi_observation_source_test import sample, NOW


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row, self.sql, self.calls = None, [], []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = self.corrupt_return = False
        self.stored_at = NOW

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT_ERROR')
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
        if sql == "SELECT pg_catalog.current_setting('transaction_isolation')":
            self.result = ('read committed',)
            return
        if sql == 'SELECT pg_catalog.pg_advisory_xact_lock(1179995906,48)':
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql in (repository.READ_SQL, repository.READ_SQL + ' FOR UPDATE'):
            self.result = deepcopy(self.row)
            return
        if sql == repository.PUBLISHED_SQL:
            self.result = (*deepcopy(self.row), self.model.stored_at) if self.row else None
            return
        if self.read_only:
            raise AssertionError('Write in read-only transaction')
        if sql.startswith('INSERT INTO operacional.unifi_observation_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_DRIVER_ERROR')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE operacional.unifi_observation_runtime'):
            if self.row is None or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, 1, {}) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result

def advance(payload, seconds=5):
    old = payload['sites'][0]['coletado_em']
    new = (datetime.fromisoformat(old) + timedelta(seconds=seconds)).isoformat()
    def convert(value):
        if isinstance(value, dict):
            return {key: convert(item) for key, item in value.items()}
        if isinstance(value, list):
            return [convert(item) for item in value]
        return new if value == old else value
    return convert(payload)


def two_sites():
    payload = sample()
    site = deepcopy(payload['sites'][0])
    site['id'], site['nome'] = 'site_2', 'PRIVATE_SECOND_SITE'
    ap = deepcopy(payload['aps'][0])
    ap['mac'], ap['site_id'], ap['site'] = '02:00:00:00:00:02', 'site_2', site['nome']
    ap['radios_nativos'].update(mac=ap['mac'], site_id='site_2')
    payload['sites'].append(site)
    payload['aps'].append(ap)
    payload.update(total_aps=2, aps_online=2, clientes_conectados=6)
    return payload


class UniFiObservationRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.UniFiObservationRepository(connection_factory=self.db.connection,
            projection_writer=lambda *_args, **_kw: None)

    def initialize(self, payload=None, verify=lambda: True):
        return self.repo.initialize(sample() if payload is None else payload, verify_source=verify)

    def test_complete_roundtrip_preserves_native_radio_wlan_and_presentation_without_side_effects(self):
        payload = sample()
        before = deepcopy(payload)
        saved = self.initialize(payload)
        payload.clear()
        saved.payload.clear()
        self.assertEqual(self.repo.read().payload, before)
        self.assertNotIn('PRIVATE', '\\n'.join(self.db.sql))
        self.assertEqual(self.db.calls, [False, True])

    def test_cas_and_identical_payload_do_not_overwrite_concurrent_publications(self):
        payload = sample()
        self.initialize(payload)
        self.assertEqual(self.repo.save(payload, expected_revision=1).revision, 1)
        changed = advance(payload)
        changed['aps'][0]['status'] = 'offline'
        saved = self.repo.save(changed, expected_revision=1)
        self.assertEqual(saved.revision, 2)
        with self.assertRaises(repository.UniFiObservationError):
            self.repo.save(payload, expected_revision=1)
        self.assertEqual(self.repo.read().payload, changed)

    def test_missing_known_site_rejects_entire_partial_publication_preserving_last_snapshot(self):
        before = two_sites()
        self.initialize(before)
        partial = advance(before)
        partial['sites'] = partial['sites'][:1]
        partial['aps'] = partial['aps'][:1]
        partial.update(total_aps=1, aps_online=1, clientes_conectados=3)
        with self.assertRaises(repository.UniFiObservationError) as error:
            self.repo.save(partial, expected_revision=1)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, before)

    def test_failed_wlan_or_unconfirmed_ap_never_replace_previous_confirmed_evidence(self):
        original = sample()
        self.initialize(original)
        for failure in ('wlan', 'ap', 'site'):
            data = advance(original)
            if failure == 'wlan':
                data['sites'][0].update(coleta_wlans_confirmada=False,
                    wlans_situacao='sem_confirmacao_api', wlans_configuradas=[], wlans_coletadas_em=None)
            elif failure == 'ap':
                data['aps'][0].update(coleta_status_confirmada=False, status='offline')
            else:
                data['sites'][0]['coleta_aps_confirmada'] = False
            with self.subTest(failure=failure), self.assertRaises(repository.UniFiObservationError):
                self.repo.save(data, expected_revision=1)
            self.assertEqual(self.repo.read().payload, original)

    def test_regression_same_collection_contradiction_and_controller_change_block_publication(self):
        original = sample()
        self.initialize(original)
        for change in ('older', 'status', 'endpoint', 'wlan'):
            data = advance(original, seconds=-5 if change == 'older' else 0 if change in ('status', 'wlan') else 5)
            if change == 'status':
                data['aps'][0]['status'] = 'offline'
            elif change == 'endpoint':
                data['controller']['ip'] = '192.0.2.16'
            elif change == 'wlan':
                data['sites'][0]['wlans_configuradas'][0]['nome'] = 'PRIVATE_CHANGED'
            with self.subTest(change=change), self.assertRaises(repository.UniFiObservationError):
                self.repo.save(data, expected_revision=1)
        self.assertEqual(self.repo.read().revision, 1)

    def test_missing_native_radio_or_lost_radio_table_receipt_preserves_last_capture(self):
        original = sample()
        self.initialize(original)
        for failure in ('missing', 'table'):
            data = advance(original)
            if failure == 'missing':
                data['aps'][0].pop('radios_nativos')
            else:
                data['aps'][0]['radios_nativos']['configuracoes'] = {
                    'situacao': 'ausente', 'registros': [], 'registros_invalidos': 0}
            with self.assertRaises(repository.UniFiObservationError):
                self.repo.save(data, expected_revision=1)
            self.assertEqual(self.repo.read().payload, original)

    def test_confirmed_new_empty_site_inventory_is_distinct_from_missing_site(self):
        original = sample()
        self.initialize(original)
        data = advance(original)
        data['aps'] = []
        data['sites'][0]['total_aps'] = 0
        data.update(total_aps=0, aps_online=0, aps_offline=0, clientes_conectados=0)
        result = self.repo.save(data, expected_revision=1)
        self.assertEqual(result.payload['aps'], [])
        self.assertEqual(len(result.payload['sites']), 1)
        self.assertEqual(original['aps'][0]['status'], 'online')

    def test_duplicate_initialize_source_change_and_commit_failure_are_safe(self):
        for verify in (lambda: False, lambda: None, lambda: 1):
            with self.assertRaises(repository.UniFiObservationError):
                self.initialize(verify=verify)
            self.assertIsNone(self.db.row)
        self.db.fail_commit = True
        with self.assertRaises(repository.UniFiObservationError) as error:
            self.initialize()
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertIsNone(self.db.row)
        self.db.fail_commit = False
        self.initialize()
        with self.assertRaises(repository.UniFiObservationError):
            self.initialize()

    def test_invalid_readback_receipts_identity_or_revision_never_confirms_write(self):
        self.db.corrupt_return = True
        with self.assertRaises(repository.UniFiObservationError):
            self.initialize()
        self.assertIsNone(self.db.row)
        self.db.corrupt_return = False
        self.db.identity = ('different_database', 'sentinel_collector', 5433)
        with self.assertRaises(repository.UniFiObservationError):
            self.initialize()
        self.db.identity = ('sentinel', 'sentinel_collector', 5433)
        for invalid in (True, 0, -1, repository.MAX_REVISION):
            with self.assertRaises(repository.UniFiObservationError):
                self.repo.save(sample(), expected_revision=invalid)

    def test_persistence_time_does_not_replace_device_collection_time_and_schema_is_private(self):
        original = sample()
        self.initialize(original)
        result = self.repo.read_published()
        self.assertEqual(result.stored_at, NOW)
        self.assertEqual(result.payload['aps'][0]['coletado_em'], original['aps'][0]['coletado_em'])
        sql = (Path(__file__).resolve().parents[2] / 'scripts/database/sql/049_unifi_observation_repository.sql').read_text()
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)
        self.assertNotIn('GRANT DELETE', sql)
        self.assertNotIn('ALTER ROLE', sql)


if __name__ == '__main__':
    unittest.main()
