from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services import switch_metadata_storage as storage
from services.switch_metadata_repository import SwitchMetadataRepository, SwitchMetadataError
from tests.unit.switch_metadata_repository_test import Model
from tests.unit import switch_metadata_test as fixtures


class SwitchMetadataStorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / 'backend.json'
        self.required = Path(self.temp.name) / 'required.json'
        for name, value in (('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, value))
        self.enterContext(patch.dict('os.environ', {
            'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))

    def configure(self):
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')

    def test_absent_configuration_keeps_legacy_without_sql(self):
        with patch.object(storage, 'SwitchMetadataRepository') as repo:
            self.assertFalse(storage.enabled())
        repo.assert_not_called()

    def test_configuration_requires_both_valid_files_and_production_context(self):
        self.configure()
        self.assertTrue(storage.enabled())
        for name, text in (('CONFIG_PATH', '{}'), ('CONFIG_PATH', 'invalid'),
                           ('REQUIRED_PATH', '{"version":true}'), ('REQUIRED_PATH', '[]')):
            with self.subTest(name=name, text=text):
                self.configure()
                getattr(storage, name).write_text(text)
                with self.assertRaises(SwitchMetadataError):
                    storage.enabled()
        self.configure()
        self.config.unlink()
        with self.assertRaises(SwitchMetadataError):
            storage.enabled()
        self.configure()
        self.required.unlink()
        with self.assertRaises(SwitchMetadataError):
            storage.enabled()
        self.configure()
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    self.assertRaises(SwitchMetadataError):
                storage.enabled()


class SwitchMetadataManagerSqlTest(unittest.TestCase):
    def setUp(self):
        fixtures.SwitchMetadataTest.setUp(self)
        self.addCleanup(self.temp_dir.cleanup)
        self.db = Model()
        self.repo = SwitchMetadataRepository(connection_factory=self.db.connection)
        self.repo.initialize({})
        self.enterContext(patch.object(storage, 'enabled', return_value=True))
        self.enterContext(patch.object(storage, 'SOURCE_PATH', self.manager.metadata_file))
        self.enterContext(patch.object(storage, 'SwitchMetadataRepository', return_value=self.repo))
        self.manager._persistir_status_switch = Mock()
        self.manager._carregar_status_cache = Mock(return_value={})
        self.manager._salvar_status_cache = Mock()

    def second_manager(self):
        other = type(self.manager).__new__(type(self.manager))
        other.__dict__.update(self.manager.__dict__)
        other.switches = deepcopy(self.manager.switches)
        return other

    def second_switch(self):
        switch = deepcopy(self.manager.switches[0])
        switch.update(host='SECOND', hostid='67890', is_core=False)
        self.manager.switches.append(switch)

    def test_manual_save_and_read_use_sql_without_metadata_json(self):
        host = self.manager.switches[0]['host']
        self.manager.atualizar_metadados(host, modelo='Manual', local='Rack', is_core=True)
        saved = self.repo.read()
        self.assertEqual(saved.revision, 2)
        self.assertEqual(saved.payload['hostid:12345']['modelo'], 'Manual')
        self.assertTrue(saved.payload['hostid:12345']['is_core'])
        projection = {'host': host, 'hostid': '12345'}
        self.manager._aplicar_metadados(projection)
        self.assertEqual(projection['local'], 'Rack')
        self.assertFalse(self.manager.metadata_file.exists())

    def test_current_sql_core_blocks_second_manager_with_stale_memory(self):
        self.second_switch()
        stale = self.second_manager()
        self.manager.atualizar_metadados(self.manager.switches[0]['host'], is_core=True)
        with self.assertRaisesRegex(ValueError, 'ja possui o switch CORE'):
            stale.atualizar_metadados('SECOND', is_core=True)
        self.assertEqual(self.repo.read().revision, 2)
        self.assertFalse(stale.switches[1]['is_core'])

    def test_unmarking_core_in_sql_allows_new_core_despite_stale_memory(self):
        self.second_switch()
        host = self.manager.switches[0]['host']
        self.manager.atualizar_metadados(host, is_core=True)
        stale = self.second_manager()
        self.manager.atualizar_metadados(host, is_core=False)
        stale.atualizar_metadados('SECOND', is_core=True)
        self.assertTrue(self.repo.read().payload['hostid:67890']['is_core'])

    def test_detector_preserves_manual_model_local_core_and_extensions(self):
        host = self.manager.switches[0]['host']
        self.manager.atualizar_metadados(host, modelo='Manual', local='Room', is_core=True)
        snapshot = self.repo.read()
        snapshot.payload['hostid:12345']['extension'] = {'items': [2, 1]}
        self.repo.save(snapshot.payload, expected_revision=snapshot.revision)
        self.assertEqual(self.manager.atualizar_modelos_detectados({host: 'Detected'}), {host: 'Manual'})
        self.assertEqual(self.repo.read().revision, 3)
        self.manager.atualizar_metadados(host, modelo='Manual 2', local='Room', is_core=True)
        self.assertEqual(self.repo.read().payload['hostid:12345']['extension'], {'items': [2, 1]})

    def test_detector_updates_firmware_model_preserving_manual_fields(self):
        host = self.manager.switches[0]['host']
        self.repo.save({'hostid:12345': {'modelo': 'Old', 'modelo_source': 'firmware',
                                       'local': 'Room', 'is_core': True}}, expected_revision=1)
        self.manager.atualizar_modelos_detectados({host: 'New'})
        record = self.repo.read().payload['hostid:12345']
        self.assertEqual((record['modelo'], record['local'], record['is_core']), ('New', 'Room', True))

    def test_failed_manual_and_detector_commits_do_not_mutate_memory_or_status(self):
        original = deepcopy(self.manager.switches)
        self.db.commit_failure = True
        host = original[0]['host']
        # Reads must succeed; inject failure only during write commit.
        original_save = self.repo.save
        self.db.commit_failure = False
        def fail(*args, **kwargs):
            self.db.commit_failure = True
            try:
                return original_save(*args, **kwargs)
            finally:
                self.db.commit_failure = False
        with patch.object(self.repo, 'save', side_effect=fail):
            for operation in (lambda: self.manager.atualizar_metadados(host, modelo='New'),
                              lambda: self.manager.atualizar_modelos_detectados({host: 'Detected'})):
                with self.assertRaises(SwitchMetadataError):
                    operation()
                self.assertEqual(self.manager.switches, original)
        self.manager._persistir_status_switch.assert_not_called()
        self.manager._salvar_status_cache.assert_not_called()
        self.assertFalse(self.manager.metadata_file.exists())

    def test_interleaved_writer_cannot_overwrite_newer_sql_or_report_local_success(self):
        host = self.manager.switches[0]['host']
        original = deepcopy(self.manager.switches)
        save = self.repo.save
        def concurrent(payload, *, expected_revision):
            save({'OTHER': {'modelo': 'concurrent'}}, expected_revision=expected_revision)
            return save(payload, expected_revision=expected_revision)
        with patch.object(self.repo, 'save', side_effect=concurrent), \
                self.assertRaises(SwitchMetadataError) as error:
            self.manager.atualizar_metadados(host, modelo='Stale')
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.manager.switches, original)
        self.assertEqual(self.repo.read().payload, {'OTHER': {'modelo': 'concurrent'}})

    def test_sql_unavailability_never_reads_or_rewrites_legacy_metadata(self):
        self.manager.metadata_file.write_text(json.dumps({'legacy': {'modelo': 'Old'}}))
        original = self.manager.metadata_file.read_bytes()
        with patch.object(self.repo, 'read', side_effect=SwitchMetadataError()), \
                self.assertRaises(SwitchMetadataError):
            self.manager._carregar_metadados()
        self.assertEqual(self.manager.metadata_file.read_bytes(), original)

    def test_revision_belongs_to_document_not_shared_manager(self):
        first = self.manager._carregar_metadados()
        second = self.manager._carregar_metadados()
        self.manager._salvar_metadados(first)
        with self.assertRaises(SwitchMetadataError):
            self.manager._salvar_metadados(second)
        with self.assertRaises(SwitchMetadataError):
            self.manager._salvar_metadados(first)

    def test_backend_changes_and_plain_dict_cannot_write_sql_or_fall_back(self):
        document = self.manager._carregar_metadados()
        with patch.object(storage, 'enabled', return_value=False), \
                self.assertRaises(SwitchMetadataError):
            self.manager._salvar_metadados(document)
        with self.assertRaises(SwitchMetadataError):
            self.manager._salvar_metadados({})
        self.assertFalse(self.manager.metadata_file.exists())

    def test_alternative_path_is_rejected_without_opening_sql(self):
        self.manager.metadata_file = self.manager.metadata_file.with_name('alternative.json')
        with patch.object(self.repo, 'read') as read, self.assertRaises(SwitchMetadataError):
            self.manager._carregar_metadados()
        read.assert_not_called()

    def test_edit_route_does_not_announce_success_on_sql_failure(self):
        from tests.unit.vpn_manager_only_test import load_function
        host = self.manager.switches[0]['host']
        flash = Mock()
        scheduler = Mock()
        namespace = {'gerenciador_switches': self.manager,
                     'request': SimpleNamespace(method='POST', form={
                         'modelo': 'New', 'local': 'Rack', 'is_core': '0'}),
                     'switch_update_scheduler': scheduler, 'flash': flash,
                     'redirect': lambda value: value,
                     'url_for': lambda endpoint, **kwargs: endpoint}
        route = load_function('editar_switch', namespace)
        with patch.object(self.repo, 'save', side_effect=SwitchMetadataError('conflito')):
            self.assertEqual(route(host), 'editar_switch')
        self.assertEqual(flash.call_args.args[1], 'error')
        self.assertFalse(any(call.args[1] == 'success' for call in flash.call_args_list))
        scheduler.list_active_schedules_for_regional.assert_not_called()

    def test_core_edit_route_keeps_active_schedule_block_before_sql(self):
        from tests.unit.vpn_manager_only_test import load_function
        scheduler = Mock()
        scheduler.list_active_schedules_for_regional.return_value = [{'id': 1}]
        flash = Mock()
        namespace = {'gerenciador_switches': self.manager,
                     'request': SimpleNamespace(method='POST', form={'is_core': '1'}),
                     'switch_update_scheduler': scheduler, 'flash': flash,
                     'redirect': lambda value: value,
                     'url_for': lambda endpoint, **kwargs: endpoint}
        route = load_function('editar_switch', namespace)
        with patch.object(self.repo, 'read') as read, patch.object(self.repo, 'save') as save:
            self.assertEqual(route(self.manager.switches[0]['host']), 'editar_switch')
        self.assertEqual(flash.call_args.args[1], 'error')
        read.assert_called_once()
        save.assert_not_called()


if __name__ == '__main__':
    unittest.main()
