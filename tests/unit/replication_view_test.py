import copy
import ast
from pathlib import Path
import unittest

from services.replication_view import build_replication_view


class ReplicationViewTest(unittest.TestCase):
    def test_page_uses_read_only_projection_not_legacy_inferences(self):
        module = ast.parse((Path(__file__).resolve().parents[2] / "web_config.py").read_text(encoding="utf-8-sig"))
        route = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "replicacao_ad")
        calls = {node.func.id for node in ast.walk(route) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertIn("build_replication_view", calls)
        self.assertNotIn("_normalize_replicacao_data", calls)
        self.assertNotIn("executar_repadmin", calls)

    def test_distinct_full_names_and_sections(self):
        data = {"servidores": [
            dict(nome="DC1.example.test", tipo="Origem", falhas=0, parceiros=5),
            dict(nome="dc1.example.test", tipo="Destino", falhas=1, parceiros=5),
            dict(nome="DC1.other.test", tipo="Destino", falhas=0, parceiros=5)]}
        result = build_replication_view(data)
        self.assertEqual((result["controllers"], result["ok"], result["problem"]), (2, 1, 1))
        self.assertEqual(len(result["rows"]), 3)

    def test_missing_values_and_zero_total_are_inconclusive(self):
        result = build_replication_view({"servidores": [
            dict(nome="A", status="OK"), dict(nome="B", falhas=0, parceiros=0),
            dict(nome="C", falhas=False, parceiros=2)]})
        self.assertEqual(result["unknown"], 3)
        self.assertIsNone(result["rows"][0]["failures"])

    def test_zero_preserved_and_operational_errors_not_fabricated_failures(self):
        result = build_replication_view({"servidores": [dict(nome="A", falhas=0, parceiros=2)],
                                         "erros_operacionais": ["1722 - A"]})
        self.assertEqual(result["rows"][0]["failures"], 0)
        self.assertEqual(result["ok"], 1)
        self.assertEqual(result["problem"], 0)
        self.assertEqual(result["errors"], ["1722 - A"])

    def test_alternative_does_not_infer_section_or_measurement_time(self):
        result = build_replication_view({"detalhes": {"controladores": [
            dict(nome="A", erros="0", sucesso_total="0 / 3", latencia="01:20:00")]}})
        self.assertEqual(result["rows"][0]["section"], "Não informada")
        self.assertEqual(result["rows"][0]["total"], 3)
        self.assertEqual(result["timestamp"], "")

    def test_whitelisted_no_mutation(self):
        data = {"timestamp": "2026-12-03T08:00:00", "password": "secret", "servidores": [
            dict(nome="A", falhas=0, parceiros=5, credentials="secret")]}
        before = copy.deepcopy(data)
        result = build_replication_view(data)
        self.assertEqual(data, before)
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["timestamp"], data["timestamp"])

    def test_empty_invalid_and_failure_without_total(self):
        self.assertEqual(build_replication_view(None)["controllers"], 0)
        result = build_replication_view({"servidores": [None, dict(nome="A", falhas=2)]})
        self.assertEqual(result["invalid"], 1)
        self.assertEqual(result["problem"], 1)


if __name__ == "__main__":
    unittest.main()
