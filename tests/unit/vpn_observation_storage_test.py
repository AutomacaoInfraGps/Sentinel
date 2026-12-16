from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from services import vpn_observation_storage as storage
from services.vpn_observation_repository import ObservationSnapshot, VPNObservationError
from tests.unit.vpn_observation_source_test import group, record

ROOT = Path(__file__).resolve().parents[2]


class VPNObservationStorageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for key, filename in (('SOURCE_PATH', 'state.json'), ('CONFIG_PATH', 'config.json'),
                              ('REQUIRED_PATH', 'required.json')):
            patcher = patch.object(storage, key, self.root / filename)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production')
        env.start()
        self.addCleanup(env.stop)
        self.repo = Mock()
        self.repo.read.return_value = ObservationSnapshot(12, group())
        self.repo.read_published.return_value = ObservationSnapshot(12, group())
        factory = patch.object(storage, 'VPNObservationRepository', return_value=self.repo)
        factory.start()
        self.addCleanup(factory.stop)

    def enable(self):
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        storage.REQUIRED_PATH.write_text('{"version":1}')

    def test_configuration_requires_both_valid_files_and_production_identity(self):
        self.assertFalse(storage.enabled())
        self.enable()
        self.assertTrue(storage.enabled())
        for value in ('{"version":true}', '{"version":1,"version":1}', '{}'):
            storage.REQUIRED_PATH.write_text(value)
            with self.assertRaises(VPNObservationError):
                storage.enabled()
        self.enable()
        storage.CONFIG_PATH.unlink()
        with self.assertRaises(VPNObservationError):
            storage.enabled()
        self.enable()
        storage.REQUIRED_PATH.unlink()
        with self.assertRaises(VPNObservationError):
            storage.enabled()
        self.enable()
        with patch.dict('os.environ', COMPUTERNAME='NOT_RIGEL'):
            with self.assertRaises(VPNObservationError):
                storage.enabled()
        self.repo.read.assert_not_called()

    def test_path_and_unavailable_sql_do_not_fall_back(self):
        self.enable()
        self.assertTrue(storage.selected(storage.SOURCE_PATH))
        with self.assertRaises(VPNObservationError):
            storage.selected(self.root / 'other.json')
        self.repo.read_published.side_effect = VPNObservationError()
        with self.assertRaises(VPNObservationError):
            storage.read()
        self.assertFalse(storage.SOURCE_PATH.exists())

    def test_one_snapshot_per_request_is_copied_and_invalidated_after_publication(self):
        self.enable()
        app = Flask(__name__)
        with app.test_request_context():
            first = storage.read()
            first.payload.clear()
            self.assertEqual(storage.read().payload, group())
            self.repo.read_published.assert_called_once()
            token = storage.begin()
            self.repo.save.return_value = ObservationSnapshot(13, group())
            storage.publish_records(group()['records'], source='vpn_manual', publication=token)
            storage.read()
            self.assertEqual(self.repo.read_published.call_count, 2)

    def test_publication_cas_is_single_use_and_cannot_cross_backend_change(self):
        self.enable()
        token = storage.begin()
        self.repo.save.return_value = ObservationSnapshot(13, group())
        storage.publish_records(group()['records'], source='vpn_manual', publication=token)
        self.assertEqual(self.repo.save.call_args.kwargs['expected_revision'], 12)
        with self.assertRaises(VPNObservationError):
            storage.publish_records(group()['records'], source='vpn_manual', publication=token)
        token = storage.begin()
        storage.CONFIG_PATH.unlink()
        storage.REQUIRED_PATH.unlink()
        with self.assertRaises(VPNObservationError):
            storage.publish_records(group()['records'], source='vpn_manual', publication=token)
        self.assertEqual(self.repo.save.call_count, 1)

    def test_map_uses_current_sql_membership_and_excludes_denied_regionals(self):
        self.enable()
        self.repo.read_published.return_value = ObservationSnapshot(12, group([
            record(tunel='CURRENT', regional='REG_A', status='offline'),
            record(tunel='DENIED', regional='REG_B'),
            record(tunel='UNBOUND', regional='SEM_REGIONAL')]))
        payload = {'regionais': [{'codigo': 'REG_A', 'vpns': [{'tunel': 'STALE'}], 'links': [1]}]}
        storage.replace_map(payload, ['REG_A', 'REG_B'])
        regional = payload['regionais'][0]
        self.assertEqual([row['tunel'] for row in regional['vpns']], ['CURRENT'])
        self.assertEqual(regional['vpns'][0]['status'], 'offline')
        self.assertEqual(regional['links'], [1])
        self.assertEqual([row['tunel'] for row in payload['unmapped']['vpns']], ['UNBOUND'])
        self.assertNotIn('DENIED', json.dumps(payload))


if __name__ == '__main__':
    unittest.main()
