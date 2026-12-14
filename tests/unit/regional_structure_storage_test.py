from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from gerenciar_regionais import GerenciadorRegionais
from services import regional_structure_storage as storage
from services.regional_structure_repository import (
    RegionalStructureError, StructureSnapshot, validate_structure,
)


REFERENCE = 'regionals/synthetic/servers/s1/senha'


def sample():
    return {'regionais': {'REG_TESTE': {'nome': 'Synthetic', 'servidores': [
        {'id': 's1', 'nome': 'Synthetic server', 'tipo': 'vm', 'ip': '192.0.2.1',
         'usuario': 'synthetic', 'senha': {'credential_ref': REFERENCE}}],
        'links': [], 'campo_desconhecido': [3, 2, 1]}},
        'configuracao': {'credential_storage': 'vault-v1'}}


class Store:
    def __init__(self):
        self.values = {REFERENCE: 'synthetic-old'}
        self.writes = []
        self.fail = False

    def get(self, reference):
        if self.fail:
            raise RuntimeError('PRIVATE VAULT DETAIL')
        return self.values[reference]

    def put(self, reference, value):
        self.writes.append(reference)
        self.values[reference] = value


class MemoryRepository:
    def __init__(self):
        self.payload = sample()
        self.revision = 1
        self.lock = threading.Lock()
        self.fail = False

    def read(self):
        if self.fail:
            raise RegionalStructureError()
        with self.lock:
            return StructureSnapshot(self.revision, deepcopy(self.payload))

    def save(self, payload, *, expected_revision):
        if self.fail:
            raise RegionalStructureError()
        payload = validate_structure(payload)
        with self.lock:
            if self.revision != expected_revision:
                raise RegionalStructureError('conflito')
            self.revision += 1
            self.payload = payload
            return StructureSnapshot(self.revision, deepcopy(payload))


class RegionalStructureStorageTest(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.repo = MemoryRepository()
        for target, kwargs in (
            ('services.regional_structure_storage.enabled', {'return_value': True}),
            ('services.regional_structure_storage.RegionalStructureRepository', {'return_value': self.repo}),
            ('gerenciar_regionais.tempfile.mkstemp', {'side_effect': AssertionError('No local write')}),
            ('gerenciar_regionais.os.path.exists', {'side_effect': AssertionError('No legacy lookup')}),
        ):
            mock = patch(target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def manager(self):
        return GerenciadorRegionais(str(storage.SOURCE_PATH), secret_store=self.store)

    def test_read_and_write_without_json_preserve_vault_and_other_sections(self):
        manager = self.manager()
        self.assertEqual(manager.regionais['regionais']['REG_TESTE']['servidores'][0]['senha'], 'synthetic-old')
        manager.editar_regional('REG_TESTE', 'Edited', estado='XX')
        self.assertEqual(self.repo.revision, 2)
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['nome'], 'Edited')
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['campo_desconhecido'], [3, 2, 1])
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['servidores'][0]['senha'],
                         {'credential_ref': REFERENCE})
        self.assertEqual(self.store.writes, [])

    def test_new_server_uses_fresh_vault_reference(self):
        manager = self.manager()
        manager.adicionar_servidor('REG_TESTE', {'id': 's2', 'nome': 'Second', 'tipo': 'vm',
            'ip': '192.0.2.2', 'usuario': 'synthetic', 'senha': 'synthetic-new'})
        reference = self.repo.payload['regionais']['REG_TESTE']['servidores'][1]['senha']['credential_ref']
        self.assertNotEqual(reference, REFERENCE)
        self.assertEqual(self.store.values[reference], 'synthetic-new')
        self.assertNotIn('synthetic-new', json.dumps(self.repo.payload))

    def test_stale_password_change_does_not_overwrite_live_vault_entry(self):
        manager = self.manager()
        self.repo.save(sample(), expected_revision=1)
        manager.regionais['regionais']['REG_TESTE']['servidores'][0]['senha'] = ' synthetic-new '
        with self.assertRaises(RegionalStructureError) as error:
            manager.salvar_regionais()
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.store.values[REFERENCE], 'synthetic-old')
        self.assertNotIn(REFERENCE, self.store.writes)
        self.assertEqual(self.store.values[self.store.writes[0]], ' synthetic-new ')
        with self.assertRaises(RegionalStructureError):
            _ = manager.regionais
        manager.recarregar_regionais()
        self.assertEqual(manager.regionais['regionais']['REG_TESTE']['servidores'][0]['senha'], 'synthetic-old')

    def test_failed_save_requires_reload_and_never_replays(self):
        manager = self.manager()
        manager.regionais['regionais']['REG_TESTE']['nome'] = 'Not committed'
        self.repo.fail = True
        with self.assertRaises(RegionalStructureError):
            manager.salvar_regionais()
        self.repo.fail = False
        with self.assertRaises(RegionalStructureError):
            manager.salvar_regionais()
        self.assertEqual(self.repo.revision, 1)
        manager.recarregar_regionais()
        self.assertEqual(manager.regionais['regionais']['REG_TESTE']['nome'], 'Synthetic')

    def test_sql_read_failure_never_uses_local_or_memory_fallback(self):
        manager = self.manager()
        self.repo.fail = True
        with self.assertRaises(RegionalStructureError):
            manager.recarregar_regionais()
        with self.assertRaises(RegionalStructureError):
            _ = manager.regionais

    def test_unavailable_vault_is_safe_failure(self):
        self.store.fail = True
        with self.assertRaises(RegionalStructureError) as error:
            self.manager()
        self.assertNotIn('PRIVATE', str(error.exception))

    def test_backend_change_during_process_is_not_silent_fallback(self):
        manager = self.manager()
        with patch.object(storage, 'enabled', return_value=False), self.assertRaises(RegionalStructureError):
            manager.salvar_regionais()

    def test_custom_source_is_not_silently_replaced_by_production_sql(self):
        with self.assertRaises(RegionalStructureError):
            GerenciadorRegionais('another-catalog.json', secret_store=self.store)

    def test_invalid_payload_is_rejected_before_writing_vault(self):
        manager = self.manager()
        manager.regionais['regionais']['REG_TESTE']['servidores'][0]['senha'] = 'new-value'
        manager.regionais['regionais']['REG_TESTE']['links'] = None
        with self.assertRaises(RegionalStructureError):
            manager.salvar_regionais()
        self.assertEqual(self.store.writes, [])

    def test_vault_failure_never_updates_sql_or_old_secret(self):
        manager = self.manager()
        manager.regionais['regionais']['REG_TESTE']['servidores'][0]['senha'] = 'synthetic-new'
        self.store.fail = True
        with self.assertRaises(RegionalStructureError):
            manager.salvar_regionais()
        self.assertEqual(self.repo.revision, 1)
        self.assertEqual(self.store.values[REFERENCE], 'synthetic-old')
        with self.assertRaises(RegionalStructureError):
            manager.salvar_regionais()

    def test_sql_save_does_not_enqueue_legacy_file_publications(self):
        manager = self.manager()
        with patch('services.operational_server_postgres.enqueue_server_snapshot') as servers, \
                patch('services.operational_link_postgres.publish_link_catalog') as links:
            manager.adicionar_link('REG_TESTE', {'id': 'link1', 'nome': 'Synthetic',
                                               'ip': '192.0.2.20', 'provedor': 'Synthetic'})
        servers.assert_not_called()
        links.assert_not_called()
        self.assertEqual(self.repo.revision, 2)

    def test_existing_nonserver_reference_is_preserved(self):
        reference = 'regionals/synthetic/link-token'
        self.store.values[reference] = 'synthetic-token'
        self.repo.payload['regionais']['REG_TESTE']['links'] = [
            {'id': 'l1', 'token': {'credential_ref': reference}}]
        manager = self.manager()
        manager.editar_regional('REG_TESTE', 'Edited')
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['links'][0]['token'],
                         {'credential_ref': reference})
        self.assertEqual(self.store.writes, [])

    def test_shared_manager_keeps_revision_and_payload_per_thread(self):
        manager = self.manager()
        barrier, saved = threading.Barrier(2), threading.Event()

        def operator():
            manager.recarregar_regionais()
            manager.regionais['regionais']['REG_TESTE']['nome'] = 'Operator edit'
            barrier.wait(timeout=5)
            try:
                manager.salvar_regionais()
            finally:
                saved.set()

        def monitor():
            manager.recarregar_regionais()
            manager.regionais['regionais']['REG_TESTE']['links_internet_auto'] = [{'id': 'auto1'}]
            barrier.wait(timeout=5)
            if not saved.wait(timeout=5):
                raise AssertionError('Operator did not complete')
            try:
                manager.salvar_regionais()
            except RegionalStructureError as error:
                return error.code
            raise AssertionError('Stale writer accepted')

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.submit(operator), executor.submit(monitor)
            first.result(timeout=10)
            self.assertEqual(second.result(timeout=10), 'conflito')
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['nome'], 'Operator edit')
        self.assertNotIn('links_internet_auto', self.repo.payload['regionais']['REG_TESTE'])


class RegionalStructureSettingsTest(unittest.TestCase):
    def test_flags_require_both_valid_files_and_production_context(self):
        with tempfile.TemporaryDirectory() as directory:
            config, guard = Path(directory) / 'config.json', Path(directory) / 'guard.json'
            with patch.object(storage, 'CONFIG_PATH', config), patch.object(storage, 'REQUIRED_PATH', guard), \
                    patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}):
                self.assertFalse(storage.enabled())
                guard.write_text('{"version":1}', encoding='utf-8')
                with self.assertRaises(RegionalStructureError):
                    storage.enabled()
                config.write_text('{"backend":"postgresql"}', encoding='utf-8')
                self.assertTrue(storage.enabled())
                with patch.dict('os.environ', {'COMPUTERNAME': 'DEV'}), self.assertRaises(RegionalStructureError):
                    storage.enabled()
                for content in ('null', '{}', '{"version":true}', 'invalid'):
                    guard.write_text(content, encoding='utf-8')
                    with self.subTest(content=content), self.assertRaises(RegionalStructureError):
                        storage.enabled()
                guard.unlink()
                with self.assertRaises(RegionalStructureError):
                    storage.enabled()

    def test_invalid_configuration_never_selects_legacy(self):
        with tempfile.TemporaryDirectory() as directory:
            config, guard = Path(directory) / 'config.json', Path(directory) / 'guard.json'
            guard.write_text('{"version":1}', encoding='utf-8')
            with patch.object(storage, 'CONFIG_PATH', config), patch.object(storage, 'REQUIRED_PATH', guard), \
                    patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}):
                for content in ('null', '{}', '{"backend":"legacy"}', 'invalid',
                                '{"backend":"postgresql","extra":true}'):
                    config.write_text(content, encoding='utf-8')
                    with self.subTest(content=content), self.assertRaises(RegionalStructureError):
                        storage.enabled()


if __name__ == '__main__':
    unittest.main()
