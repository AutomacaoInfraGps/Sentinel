"""Existing page choice and public summary contract stay independent of SQL availability."""

import ast
from copy import deepcopy
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from services import replication_reader as reader
from services.replication_view import build_replication_view
from tests.unit import replication_reader_test as fixtures
from tests.unit import operational_replication_catalog_test as native
from tests.unit.vpn_manager_only_test import load_function


class ReplicationViewsReaderTest(unittest.TestCase):
    setUp = fixtures.ReplicationReaderTest.setUp
    prepare = fixtures.ReplicationReaderTest.prepare
    load = fixtures.ReplicationReaderTest.load

    def page(self, local, public):
        namespace = {'load_data': lambda group: deepcopy(local), '_load_public_replicacao_json': lambda: deepcopy(public),
                     'url_for': lambda name: '/api/replicacao/coleta',
                     'render_template': lambda template, **kwargs: kwargs}
        load_function('_get_replicacao_total', namespace)
        load_function('_choose_replicacao_data', namespace)
        return load_function('replicacao_ad', namespace), namespace

    def summary(self, payload):
        public = self.root / 'Public'
        public.mkdir(exist_ok=True)
        path = public / 'replicacao.json'
        path.write_text(json.dumps(payload), encoding='ascii')
        return load_function('api_public_status_replicacao', {'jsonify': lambda value: value}), path

    def test_page_projects_the_selected_payload_not_the_sql_inventory_or_a_different_source(self):
        self.load()
        local = native.payload()
        page, _ = self.page(local, None)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = page()
        self.assertEqual(result['replication'], build_replication_view(local))
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['replicacao']['fontes']['postgresql'], 1)

    def test_preexisting_public_source_choice_and_alternative_schema_are_preserved_without_sql_guessing(self):
        self.load()
        alternative = {'timestamp': '2026-11-18T10:43:47', 'controladores': 100,
                       'detalhes': {'controladores': [{'nome': 'PRIVATE.other.test', 'erros': 2}]}}
        page, _ = self.page(native.payload(), alternative)
        self.assertEqual(page()['replication'], build_replication_view(alternative))
        counts = reader.read_audit_snapshot()['por_superficie']['replicacao']['fontes']
        self.assertEqual(counts, {'postgresql': 0, 'cache_local': 1})

    def test_public_api_preserves_summary_shape_and_does_not_return_controller_or_error_text(self):
        self.load()
        payload = native.payload()
        summary, path = self.summary(payload)
        original = path.read_bytes()
        with patch.dict(os.environ, {'USERPROFILE': str(self.root)}), patch.object(reader, 'fetch_snapshot') as fetch:
            result = summary()
        self.assertEqual(result, {'status': 'erro', 'controladores': 34, 'erros': 3, 'ultima_verificacao': '10:43',
                                  'detalhes': {'servidores_saudaveis': 32, 'servidores_problemas': 2,
                                               'erros_operacionais': 1}})
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['resumo_publico']['fontes']['postgresql'], 1)
        fetch.assert_not_called()

    def test_changed_public_cache_stays_local_and_missing_public_file_does_not_get_repopulated_from_sql(self):
        self.load()
        payload = native.payload(total_servidores=99)
        summary, path = self.summary(payload)
        with patch.dict(os.environ, {'USERPROFILE': str(self.root)}):
            self.assertEqual(summary()['controladores'], 99)
            path.unlink()
            self.assertEqual(summary()['status'], 'sem_dados')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['resumo_publico']['fontes']['postgresql'], 0)

    def test_optional_reader_failure_keeps_existing_page_and_api_behavior(self):
        self.load()
        payload = native.payload()
        page, _ = self.page(payload, None)
        summary, _ = self.summary(payload)
        with patch.object(reader, 'project_payload', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(page()['replication'], build_replication_view(payload))
            with patch.dict(os.environ, {'USERPROFILE': str(self.root)}):
                self.assertEqual(summary()['controladores'], 34)

    def test_startup_is_optional_and_the_read_routes_never_execute_collectors_or_write_source(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        for name in ('replicacao_ad', 'api_public_status_replicacao'):
            function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
            names = {node.func.id for node in ast.walk(function) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
            self.assertFalse(names & {'executar_repadmin', '_run_repadmin_direct', '_normalize_replicacao_data'})
            self.assertNotIn('dump', {node.func.attr for node in ast.walk(function)
                                      if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)})
        startup = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(startup) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.replication_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(startup)))


if __name__ == '__main__':
    unittest.main()
