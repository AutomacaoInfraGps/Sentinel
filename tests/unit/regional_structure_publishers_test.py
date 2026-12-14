"""Regional dependencies and actual CRUD handlers with synthetic data, no app import."""

import ast
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask, jsonify, make_response, request
from services import operational_ap_postgres as aps
from services import operational_wlan_postgres as wlans
from services import operational_switch_postgres as switches
from services import operational_vpn_postgres as vpns
from services import regional_structure_storage as storage
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot


ROOT = Path(__file__).resolve().parents[2]
REGIONS = {'regionais': {'REG_TEST': {'nome': 'Synthetic', 'servidores': [], 'links': [],
                                    'token': {'credential_ref': 'synthetic/token'}}}}
NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)


class RegionalPublicationTest(unittest.TestCase):
    def cases(self):
        logger = Mock()
        return (
            (aps, 'publish_ap_catalog', 'prepare_ap_snapshot', 'save_ap_publication', aps.REGIONALS_PATH,
             ({}, aps.SOURCE_PATH, logger)),
            (wlans, 'publish_wlan_catalog', 'prepare_wlan_snapshot', 'save_wlan_publication', wlans.REGIONALS_PATH,
             ({}, wlans.SOURCE_PATH, logger)),
            (switches, 'publish_switch_cache', 'prepare_switch_snapshot', 'save_switch_publication', switches.REGIONAL_PATH,
             ({}, switches.CACHE_PATH, NOW, False, logger)),
            (vpns, 'publish_vpn_records', 'prepare_vpn_snapshot', 'save_vpn_publication', vpns.REGIONAL_PATH,
             ([], vpns.STATE_PATH, logger)),
        )

    def test_each_publisher_reads_sql_not_retired_json_or_vault(self):
        for module, publish, prepare, save, path, args in self.cases():
            repository = Mock()
            repository.read.return_value = StructureSnapshot(7, REGIONS)
            with self.subTest(publisher=publish), patch.object(storage, 'enabled', return_value=True), \
                    patch.object(storage, 'SOURCE_PATH', path), \
                    patch.object(storage, 'RegionalStructureRepository', return_value=repository), \
                    patch.object(Path, 'read_bytes', side_effect=AssertionError('No legacy read')), \
                    patch('core.secret_store.JsonSecretStore') as vault, \
                    patch.object(module, prepare, return_value=SimpleNamespace()) as prepared, \
                    patch.object(module, save, return_value=SimpleNamespace()) as saved, \
                    patch.object(module, 'shadow_enabled', return_value=False), \
                    patch.object(module, 'connect_collector') as connect:
                self.assertTrue(getattr(module, publish)(*args))
                self.assertEqual(prepared.call_args.args[1], REGIONS)
                repository.read.assert_called_once_with()
                saved.assert_called_once()
                vault.assert_not_called()
                connect.assert_not_called()

    def test_sql_failure_is_not_prepared_saved_or_reported_as_success(self):
        for module, publish, prepare, save, path, args in self.cases():
            repository = Mock()
            repository.read.side_effect = RegionalStructureError()
            with self.subTest(publisher=publish), patch.object(storage, 'enabled', return_value=True), \
                    patch.object(storage, 'SOURCE_PATH', path), \
                    patch.object(storage, 'RegionalStructureRepository', return_value=repository), \
                    patch.object(Path, 'read_bytes', side_effect=AssertionError('No fallback')), \
                    patch.object(module, prepare) as prepared, patch.object(module, save) as saved, \
                    patch.object(module, '_safe_warning') as warning:
                self.assertFalse(getattr(module, publish)(*args))
                prepared.assert_not_called()
                saved.assert_not_called()
                warning.assert_called_once()

    def test_strict_legacy_parser_still_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.json'
            path.write_text('{"regionais":{},"regionais":{}}', encoding='utf-8')
            with patch.object(storage, 'enabled', return_value=False), self.assertRaises(ValueError):
                storage.read_publication_structure(path)


class RegionalCrudErrorsTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.source = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))

    def handler(self, name, manager):
        node = next(item for item in self.source.body if isinstance(item, ast.FunctionDef) and item.name == name)
        node.decorator_list = []
        namespace = {'gerenciador_regionais': manager, 'jsonify': jsonify, 'request': request}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'isolated-regional-api', 'exec'), namespace)
        return namespace[name]

    def test_six_actual_mutation_handlers_return_typed_failure_without_retry(self):
        cases = (
            ('api_salvar_regional', (), 'atualizar_regional'),
            ('api_salvar_servidor_regional', ('REG_TEST',), 'atualizar_servidor'),
            ('api_salvar_link_regional', ('REG_TEST',), 'atualizar_link'),
            ('api_excluir_regional', ('REG_TEST',), 'remover_regional'),
            ('api_excluir_servidor_regional', ('REG_TEST', 's1'), 'remover_servidor'),
            ('api_excluir_link_regional', ('REG_TEST', 'l1'), 'remover_link'),
        )
        data = {'codigo': 'REG_TEST', 'codigo_original': 'REG_TEST', 'editando': True,
                'nome': 'Synthetic', 'id': 's1', 'ip': '192.0.2.1', 'usuario': 'synthetic',
                'funcao': 'Synthetic', 'provedor': 'Synthetic'}
        for name, args, mutation in cases:
            for code, expected_status in (('conflito', 409), ('indisponivel', 503),
                                          ('nao_inicializado', 503), ('dados_invalidos', 400)):
                manager = Mock()
                manager.obter_regional.return_value = {'nome': 'Synthetic'}
                manager.obter_servidor.return_value = {'id': 's1', 'senha': 'SYNTHETIC'}
                manager.obter_link.return_value = {'id': 's1'}
                error = RegionalStructureError(code)
                error.private_detail = 'PRIVATE DRIVER OR SECRET'
                getattr(manager, mutation).side_effect = error
                with self.subTest(handler=name, code=code), self.app.test_request_context('/', json=data):
                    response = make_response(self.handler(name, manager)(*args))
                    self.assertEqual(response.status_code, expected_status)
                    self.assertFalse(response.get_json()['success'])
                    self.assertEqual(response.get_json()['code'], code)
                    self.assertNotIn('PRIVATE', response.get_data(as_text=True))
                    getattr(manager, mutation).assert_called_once()

    def test_legacy_delete_success_and_missing_record_are_unchanged(self):
        manager = Mock()
        delete = self.handler('api_excluir_regional', manager)
        with self.app.test_request_context('/'):
            manager.remover_regional.return_value = (True, 'Synthetic removed')
            self.assertEqual(make_response(delete('REG_TEST')).status_code, 200)
            manager.remover_regional.return_value = (False, 'Synthetic missing')
            self.assertEqual(make_response(delete('REG_TEST')).status_code, 404)


if __name__ == '__main__':
    unittest.main()
