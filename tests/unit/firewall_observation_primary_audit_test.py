from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch
import unittest

from scripts.database import audit_firewall_reader as audit, audit_readers
from services import firewall_reader as reader, firewall_observation_storage as storage
from services.firewall_observation_repository import FirewallObservationError
from tests.unit import firewall_observation_consumers_test as fixtures


class FirewallPrimaryAuditTest(unittest.TestCase):
    def setUp(self):
        fixtures.FirewallObservationConsumersTest.setUp(self)
        self.now = datetime.now(timezone.utc)
        self.db.stored_at = self.now - timedelta(seconds=1)
        self.enterContext(patch.object(reader, 'STATUS_PATH', self.root / 'status.json'))
        self.enterContext(patch.object(reader, '_now', return_value=self.now))
        self.enterContext(patch.object(reader, '_snapshot', {}))
        self.enterContext(patch.object(reader, '_loaded_at', None))

    def collect(self):
        return fixtures.FirewallObservationConsumersTest.collect(self)

    def test_worker_and_default_audits_use_sanitized_primary_telemetry(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=AssertionError('No old mirror')):
            self.assertTrue(reader.refresh())
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['registros_confirmados'], 1)
        self.assertNotIn('PRIVATE', json.dumps(status))
        with patch.object(storage, 'read', side_effect=AssertionError('No SQL in default audit')):
            self.assertTrue(audit.inspect_primary()['prontidao_confirmada'])
            self.assertTrue(audit_readers.inspect_reader('firewalls', 'firewall_reader', self.now)['prontidao_confirmada'])

    def test_sql_failure_or_invalid_flags_never_reports_zero_as_confirmed(self):
        self.assertTrue(reader.refresh())
        self.db.row = None
        self.assertFalse(reader.refresh())
        report = audit.inspect_primary(check_database=True)
        self.assertFalse(report['estado_sql_confirmado'])
        self.assertIsNone(report['registros_confirmados'])
        self.required.write_text('invalid')
        self.assertFalse(reader.refresh())
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['modo'], 'indisponivel')

    def test_explicit_database_check_works_without_cache_or_telemetry(self):
        self.assertFalse(self.source.exists())
        report = audit.inspect_primary(check_database=True)
        self.assertTrue(report['estado_sql_confirmado'])
        self.assertEqual(report['licencas_confirmadas'], 1)
        self.assertFalse(report['cadastro_json_lido'])

    def test_stale_or_invalid_primary_status_never_confirms_readiness(self):
        reader.refresh()
        baseline = json.loads(reader.STATUS_PATH.read_text())
        baseline['consultado_em_utc'] = (self.now - timedelta(seconds=11)).isoformat()
        self.assertFalse(audit_readers.summarize_firewall_primary_status(
            baseline, now=self.now, max_age=10)['prontidao_confirmada'])
        for key, value in (('revisao', True), ('licencas_confirmadas', -1)):
            bad = deepcopy(baseline)
            bad[key] = value
            with self.assertRaises(ValueError):
                audit_readers.summarize_firewall_primary_status(bad, now=self.now, max_age=10)

    def test_primary_projection_updates_only_exact_scoped_identity_and_preserves_overlay(self):
        record = {'serial': 'PRIVATE_SERIAL', 'regional': 'REG_TEST', 'licencas': [{'nome': 'STALE'}]}
        denied = dict(record, regional='REG_DENIED')
        projected = reader.project_records([record, denied], operational=True, audit_surface='notificacoes')
        self.assertEqual(len(projected), 1)
        self.assertEqual(projected[0]['licencas'][0]['expiracao'], 2000000000)
        record.update(em_manutencao=True, status='maintenance', status_disponibilidade='maintenance')
        self.assertEqual(reader.project_records([record], operational=True)[0]['status'], 'maintenance')
        self.assertEqual(record['licencas'], [{'nome': 'STALE'}])
        self.db.row = None
        with self.assertRaises(FirewallObservationError):
            reader.project_records([record])

    def test_grouped_projection_reads_sql_once_and_never_opens_legacy_cache(self):
        record = {'serial': 'PRIVATE_SERIAL', 'licencas': []}
        with patch.object(storage, 'read', wraps=storage.read) as read:
            groups = reader.project_primary_groups({'REG_TEST': [record], 'DENIED': [record]}, operational=True)
        read.assert_called_once()
        self.assertEqual(len(groups['REG_TEST']), 1)
        self.assertEqual(groups['DENIED'], [])
        self.assertEqual(groups['REG_TEST'][0]['licencas'][0]['expiracao'], 2000000000)

    def test_primary_maintenance_never_becomes_online_in_operational_projection(self):
        snapshot = self.repo.read()
        snapshot.payload['firewalls_por_regional']['REG_TEST'][0]['status_disponibilidade'] = 'maintenance'
        self.repo.save(snapshot.payload, expected_revision=snapshot.revision)
        record = {'serial': 'PRIVATE_SERIAL', 'regional': 'REG_TEST'}
        self.assertEqual(reader.project_records([record], operational=True)[0]['status'], 'maintenance')
