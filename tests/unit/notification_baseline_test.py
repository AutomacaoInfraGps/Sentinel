import unittest
from unittest.mock import MagicMock

from tests.unit.vpn_manager_only_test import load_function


class NotificationBaselineTests(unittest.TestCase):
    def test_central_baseline_records_include_only_unresolved_differences(self):
        load_cache = MagicMock()
        load_cache.return_value = {
            "atualizado_em": "2026-09-22T15:00:00",
            "dispositivos": {
                "__fortimanager__": {
                    "nome": "FortiManager",
                    "tipo": "fortimanager",
                    "novos": ["admin.novo"],
                    "removidos": [],
                },
                "__fortianalyzer__": {
                    "nome": "FortiAnalyzer",
                    "tipo": "fortianalyzer",
                    "novos": [],
                    "removidos": ["admin.removido"],
                },
                "FGT_REG_TESTE": {
                    "nome": "FGT_REG_TESTE",
                    "tipo": "fortigate",
                    "novos": ["admin.regional"],
                    "removidos": [],
                },
            },
        }

        function = load_function('_notification_central_admin_baseline_records', {
            '_carregar_cache_dashboard': load_cache,
            '_admin_leitura_sql': lambda payload, **kwargs: (payload, None),
        })
        records = function()

        self.assertEqual(["FortiManager", "FortiAnalyzer"], [item["nome"] for item in records])
        self.assertTrue(all(item["baseline_pending"] for item in records))
        self.assertTrue(all(item["status"] == "alerta" for item in records))

    def test_approved_central_baseline_does_not_create_notification_record(self):
        load_cache = MagicMock()
        load_cache.return_value = {
            "atualizado_em": "2026-09-22T15:00:00",
            "dispositivos": {
                "__fortimanager__": {
                    "nome": "FortiManager",
                    "tipo": "fortimanager",
                    "novos": [],
                    "removidos": [],
                },
            },
        }

        function = load_function('_notification_central_admin_baseline_records', {
            '_carregar_cache_dashboard': load_cache,
            '_admin_leitura_sql': lambda payload, **kwargs: (payload, None),
        })
        self.assertEqual([], function())


if __name__ == "__main__":
    unittest.main()
