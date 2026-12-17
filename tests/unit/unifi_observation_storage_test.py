from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from services import unifi_observation_storage as storage
from services.unifi_observation_repository import ObservationSnapshot, UniFiObservationError
from tests.unit.unifi_observation_source_test import sample, NOW

ROOT = Path(__file__).resolve().parents[2]


class UniFiObservationStorageTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        for key, name in (('CONFIG_PATH', 'config.json'), ('REQUIRED_PATH', 'required.json'), ('SOURCE_PATH', 'unifi.json')):
            self.enterContext(patch.object(storage, key, self.root / name))
        self.enterContext(patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'))
        self.payload = sample()
        self.repo = Mock()
        snapshot = ObservationSnapshot(12, self.payload, NOW)
        self.repo.read.return_value = snapshot
        self.repo.read_projection.return_value = (snapshot, {'site_1': 'REG_PRIVATE'})
        self.repo.save.side_effect = lambda payload, **kw: ObservationSnapshot(13, deepcopy(payload), NOW)
        self.enterContext(patch.object(storage, 'UniFiObservationRepository', return_value=self.repo))

    def enable(self):
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        storage.REQUIRED_PATH.write_text('{"version":1}')

    def test_selection_requires_complete_configuration_and_runtime_without_sql_fallback(self):
        self.assertFalse(storage.enabled())
        self.enable()
        self.assertTrue(storage.enabled())
        for value in ('{"version":true}', '{}', '{"version":1,"version":1}'):
            storage.REQUIRED_PATH.write_text(value)
            with self.assertRaises(UniFiObservationError):
                storage.enabled()
        self.enable()
        storage.CONFIG_PATH.unlink()
        with self.assertRaises(UniFiObservationError):
            storage.enabled()
        self.enable()
        storage.REQUIRED_PATH.unlink()
        with self.assertRaises(UniFiObservationError):
            storage.enabled()
        self.enable()
        with patch.dict('os.environ', COMPUTERNAME='NOT_RIGEL'):
            with self.assertRaises(UniFiObservationError):
                storage.enabled()
        with self.assertRaises(UniFiObservationError):
            storage.selected(self.root / 'alternative.json')
        self.repo.read.assert_not_called()

    def test_many_display_lookups_share_one_projection_and_return_detached_payload(self):
        self.enable()
        app = Flask(__name__)
        with app.test_request_context():
            for _ in range(100):
                self.assertTrue(storage.display_enabled())
                self.assertEqual(storage.resolve_site({'REG_PRIVATE': {}}, 'PRIVATE_SITE'), 'REG_PRIVATE')
            first = storage.read()
            first.payload.clear()
            self.assertEqual(storage.read().payload, self.payload)
        self.repo.read_projection.assert_called_once()

    def test_publication_revision_precedes_save_is_single_use_and_rechecks_mode(self):
        self.enable()
        publication = storage.begin()
        self.assertEqual(publication.revision, 12)
        storage.publish(storage.SOURCE_PATH, self.payload, publication)
        self.assertEqual(self.repo.save.call_args.kwargs['expected_revision'], 12)
        with self.assertRaises(UniFiObservationError):
            storage.publish(storage.SOURCE_PATH, self.payload, publication)
        publication = storage.begin()
        storage.CONFIG_PATH.unlink()
        storage.REQUIRED_PATH.unlink()
        with self.assertRaises(UniFiObservationError):
            storage.publish(storage.SOURCE_PATH, self.payload, publication)
        self.assertEqual(self.repo.save.call_count, 1)

    def test_catalog_and_ap_selection_require_exact_current_native_identity_and_binding(self):
        self.enable()
        self.assertEqual(storage.project_aps(self.payload['aps'], controller=self.payload['controller'],
            regional='REG_PRIVATE'), self.payload['aps'])
        for field, value in (('mac', '02:00:00:00:00:99'), ('site_id', 'wrong'), ('regional', 'REG_DENIED')):
            row = dict(self.payload['aps'][0], **{field: value})
            with self.assertRaises(UniFiObservationError):
                storage.project_aps([row], controller=self.payload['controller'], regional='REG_PRIVATE')
        changed = deepcopy(self.payload)
        changed['aps'][0]['radios_nativos']['configuracoes']['registros'][0]['canal'] = 99
        with self.assertRaises(UniFiObservationError):
            storage.validate_catalog(changed, {'REG_PRIVATE': {}})

    def test_sql_failure_never_reads_local_source(self):
        self.enable()
        self.repo.read_projection.side_effect = UniFiObservationError('conflito')
        with self.assertRaises(UniFiObservationError):
            storage.read()
        self.assertFalse(storage.SOURCE_PATH.exists())


class UniFiWriteGuardTest(unittest.TestCase):
    def test_primary_authority_blocks_all_six_legacy_sql_entrypoints_before_table_locks(self):
        from services import operational_ap_postgres, operational_wlan_postgres
        from scripts.database import import_ap_catalog, import_wlan_catalog, import_ap_radio_catalog, sync_ap_radio_catalog
        from services.unifi_observation_write_guard import UniFiWriteBlocked, LOCK_SQL
        for module, name in ((operational_ap_postgres, 'write_ap_snapshot'),
            (operational_wlan_postgres, 'write_wlan_snapshot'), (sync_ap_radio_catalog, 'write_catalog'),
            (import_ap_catalog, 'write_ap_catalog'), (import_wlan_catalog, 'write_wlan_catalog'),
            (import_ap_radio_catalog, 'write_catalog')):
            with self.subTest(module=module.__name__):
                connection, cursor = Mock(), Mock()
                connection.cursor.return_value = cursor
                cursor.__enter__ = Mock(return_value=cursor)
                cursor.__exit__ = Mock(return_value=False)
                cursor.fetchone.side_effect = [('read committed',), (True,), (True,)]
                with patch.object(module, '_identity'), self.assertRaises(UniFiWriteBlocked):
                    getattr(module, name)(connection, Mock())
                statements = [call.args[0] for call in cursor.execute.call_args_list]
                self.assertIn(LOCK_SQL, statements)
                self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'LOCK TABLE ')) for sql in statements))

    def test_legacy_guard_refuses_unknown_state_and_non_read_committed_transaction(self):
        from services.unifi_observation_write_guard import require_legacy_unifi_writer, UniFiWriteBlocked
        for rows in ((('repeatable read',),), (('read committed',), None),
                     (('read committed',), (True,), (1,))):
            cursor = Mock()
            cursor.fetchone.side_effect = rows
            with self.assertRaises(UniFiWriteBlocked):
                require_legacy_unifi_writer(cursor)
        for rows in ((('read committed',), (False,)), (('read committed',), (True,), (False,))):
            cursor = Mock()
            cursor.fetchone.side_effect = rows
            require_legacy_unifi_writer(cursor)


if __name__ == '__main__':
    unittest.main()
