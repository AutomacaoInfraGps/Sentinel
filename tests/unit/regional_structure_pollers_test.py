"""Real builders with temporary inputs and a synthetic SQL regional source."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from services import operational_admins as admins
from services import operational_sla_contacts as sla
from services import operational_regional_metadata as metadata
from services import regional_structure_storage as storage
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot
from tests.unit.operational_admin_shadow_test import files as admin_files, snapshot as admin_snapshot
from tests.unit.operational_admin_catalog_test import sources as admin_sources
from tests.unit.operational_sla_contacts_shadow_test import files as sla_files, snapshot as sla_snapshot
from tests.unit.operational_regional_metadata_sources_audit_test import payload as metadata_payload


NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)


class RegionalStructurePollersTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'estrutura_regionais.json'
        self.payload = metadata_payload(password={'credential_ref': 'synthetic/secret'})
        self.revision = 7
        self.repo = Mock()
        self.repo.read.side_effect = lambda: StructureSnapshot(self.revision, deepcopy(self.payload))
        for target, kwargs in (
            ('services.regional_structure_storage.enabled', {'return_value': True}),
            ('services.regional_structure_storage.SOURCE_PATH', {'new': self.source}),
            ('services.regional_structure_storage.RegionalStructureRepository', {'return_value': self.repo}),
        ):
            mock = patch(target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def test_sql_projection_is_versioned_and_contains_no_accesses(self):
        self.payload['regionais']['REG_PRIVATE']['servidores'] = [
            {'id': 's1', 'ip': '192.0.2.1', 'senha': {'credential_ref': 'synthetic/secret'}}]
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No source file')), \
                patch('core.secret_store.JsonSecretStore') as vault:
            capture = storage.capture_regional_source(self.source)
            self.assertTrue(storage.regional_source_unchanged(self.source, capture))
        vault.assert_not_called()
        payload = json.loads(capture.content)
        self.assertEqual(payload['origem_cadastro'], {'backend': 'postgresql', 'revisao': 7})
        self.assertNotIn('servidores', payload['regionais']['REG_PRIVATE'])
        self.assertNotIn('credential_ref', capture.content.decode())
        self.assertNotIn('PRIVATE', repr(capture))

    def test_revision_aba_and_same_revision_content_change_are_detected(self):
        capture = storage.capture_regional_source(self.source)
        self.revision += 2
        self.assertFalse(storage.regional_source_unchanged(self.source, capture))
        self.revision = 7
        self.payload['regionais']['REG_PRIVATE']['descricao'] = 'Changed'
        self.assertFalse(storage.regional_source_unchanged(self.source, capture))

    def test_backend_switch_during_capture_never_reads_legacy_file(self):
        capture = storage.capture_regional_source(self.source)
        with patch.object(storage, 'enabled', return_value=False), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('No downgrade')), \
                self.assertRaises(RegionalStructureError):
            storage.regional_source_unchanged(self.source, capture)

    def test_legacy_capture_preserves_exact_bytes_and_detects_changes(self):
        self.source.write_bytes(b'{ "regionais":{} }\n')
        with patch.object(storage, 'enabled', return_value=False):
            capture = storage.capture_regional_source(self.source)
            self.assertEqual(capture.content, b'{ "regionais":{} }\n')
            self.assertEqual(capture.provenance(), {})
            self.assertTrue(storage.regional_source_unchanged(self.source, capture))
            self.source.write_bytes(b'changed')
            self.assertFalse(storage.regional_source_unchanged(self.source, capture))
        self.repo.read.assert_not_called()

    def prepare_sla(self):
        sla_files(self.root)
        expected = sla_snapshot(self.root, NOW)
        self.payload = {'regionais': {'REG_BAHIA': {'nome': 'Bahia',
                        'password': {'credential_ref': 'synthetic/secret'}}}}
        self.source.unlink()
        return expected

    def prepare_admin(self):
        values = admin_sources()
        admin_files(self.root, values)
        expected = admin_snapshot(self.root, values, NOW)
        self.payload = {'regionais': {'REG_TEST': {'senha': {'credential_ref': 'synthetic/secret'}}}}
        self.source.unlink()
        return expected

    def test_sla_builder_keeps_contacts_and_never_modifies_workbook(self):
        expected = self.prepare_sla()
        original = (self.root / 'source.xlsx').read_bytes()
        with patch.object(sla, 'PROJECT_ROOT', self.root), patch.object(sla, 'connect_collector') as connect:
            current = sla.read_current_snapshot(NOW)
            sla.verify_current(current)
        self.assertEqual(current.catalog.contacts, expected.catalog.contacts)
        self.assertEqual(current.catalog.assignments, expected.catalog.assignments)
        self.assertEqual(current.summary()['base_hash_catalogo_regional'], 'projecao_sql_versionada')
        self.assertNotIn('PRIVATE', json.dumps(current.summary()))
        self.assertEqual((self.root / 'source.xlsx').read_bytes(), original)
        self.assertFalse(self.source.exists())
        connect.assert_not_called()

    def test_admin_builder_keeps_observations_and_baseline_separate(self):
        expected = self.prepare_admin()
        original = (self.root / 'baseline.json').read_bytes()
        with patch.object(admins, 'PROJECT_ROOT', self.root), patch.object(admins, 'connect_collector') as connect:
            current = admins.read_current_snapshot('America/Sao_Paulo', NOW)
            admins.verify_current(current)
        self.assertEqual(current.catalog.observed, expected.catalog.observed)
        self.assertEqual(current.catalog.approved, expected.catalog.approved)
        self.assertEqual(current.catalog.differences, expected.catalog.differences)
        self.assertEqual(current.summary()['origem_catalogo_regional'], 'postgresql')
        self.assertNotIn('PRIVATE', json.dumps(current.summary()))
        self.assertEqual((self.root / 'baseline.json').read_bytes(), original)
        self.assertFalse(self.source.exists())
        connect.assert_not_called()

    def test_metadata_keeps_declared_publication_and_labels_projection_hash(self):
        self.payload['configuracao']['ultima_atualizacao'] = '2026-12-14T08:00:00'
        with patch.object(metadata, 'SOURCE_PATH', self.source), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('No source file')):
            catalog = metadata.read_current_catalog(NOW)
        self.assertEqual(catalog.source[3], '2026-12-14T08:00:00')
        self.assertEqual(catalog.summary()['base_hash_catalogo_regional'], 'projecao_sql_versionada')
        self.assertEqual(catalog.summary()['revisao_catalogo_regional'], 7)
        self.assertNotIn('PRIVATE', json.dumps(catalog.summary()))

    def test_all_three_builders_refuse_concurrent_sql_change(self):
        cases = ((sla, self.prepare_sla, 'build_contact_catalog', lambda: sla.read_current_snapshot(NOW)),
                 (admins, self.prepare_admin, 'build_admin_catalog',
                  lambda: admins.read_current_snapshot('America/Sao_Paulo', NOW)),
                 (metadata, lambda: None, 'build_catalog', lambda: metadata.read_current_catalog(NOW)))
        for module, prepare, builder, read in cases:
            if module == metadata:
                self.payload = metadata_payload(password={'credential_ref': 'synthetic/secret'})
            prepare()
            original = getattr(module, builder)

            def changed(*args, **kwargs):
                result = original(*args, **kwargs)
                self.revision += 1
                return result

            with self.subTest(module=module.__name__), patch.object(module, 'PROJECT_ROOT', self.root), \
                    patch.object(metadata, 'SOURCE_PATH', self.source), patch.object(module, builder, side_effect=changed), \
                    self.assertRaises((sla.SnapshotError, metadata.ImportErrorSafe)):
                read()

    def test_sql_failure_never_retries_the_regional_file(self):
        self.repo.read.side_effect = RegionalStructureError()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No fallback')), \
                self.assertRaises(RegionalStructureError):
            storage.capture_regional_source(self.source)


if __name__ == '__main__':
    unittest.main()
