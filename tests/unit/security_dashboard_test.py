import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard_security_sections import build_security_dashboard


class SecurityDashboardTests(unittest.TestCase):
    def setUp(self):
        isolate = patch('services.regional_structure_storage.enabled', return_value=False)
        isolate.start()
        self.addCleanup(isolate.stop)

    def test_firewall_rows_include_all_licenses_and_availability(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "output").mkdir()
            (root / "estrutura_regionais.json").write_text(
                json.dumps({"regionais": {"REG_TESTE": {"nome": "REG_TESTE"}}}),
                encoding="utf-8",
            )
            cache = {
                "atualizado_em": "2026-08-26T12:00:00",
                "firewalls_por_regional": {
                    "REG_TESTE": [
                        {
                            "nome": "FW-ONLINE",
                            "ip": "10.0.0.1",
                            "status_disponibilidade": "online",
                            "licencas": [
                                {"nome": "forticare", "status": "valid", "dias_restantes": 100},
                                {
                                    "nome": "fortiguard",
                                    "status": "valid",
                                    "dias_restantes": 45,
                                },
                            ],
                        },
                        {
                            "nome": "FW-OFFLINE",
                            "ip": "10.0.0.2",
                            "status_disponibilidade": "offline",
                            "licencas": [{"nome": "forticare", "status": "offline"}],
                        },
                    ]
                },
            }
            (root / "output" / "dashboard_firewalls_cache.json").write_text(
                json.dumps(cache), encoding="utf-8"
            )
            (root / "output" / "dashboard_admins_cache.json").write_text("{}", encoding="utf-8")

            dashboard = build_security_dashboard(root)
            detail = dashboard["firewall_detail"]
            licence_detail = dashboard["firewall_licence_detail"]

            self.assertIn("fortiguard", licence_detail)
            self.assertIn('data-status="warning"', licence_detail)
            self.assertIn('data-fw-status="offline"', detail)
            self.assertEqual(dashboard["firewall_counts"]["warning"], 1)
            self.assertEqual(dashboard["firewall_availability_counts"]["offline"], 1)

    def test_checklist_omits_inactive_firewall_and_unavailable_license(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "output").mkdir()
            (root / "estrutura_regionais.json").write_text(
                json.dumps({"regionais": {"REG_TESTE": {"nome": "REG_TESTE"}}}),
                encoding="utf-8",
            )
            cache = {
                "firewalls_por_regional": {
                    "REG_TESTE": [{
                        "nome": "FW-INATIVO",
                        "status_disponibilidade": "inativo",
                        "licencas": [{
                            "nome": "forticare",
                            "status": "indisponivel",
                            "motivo": "FortiManager sem tunel com o firewall",
                            "expiracao": 1798675200,
                            "dias_restantes": 120,
                            "ultima_coleta_valida": "2026-08-31T08:00:00",
                            "dados_anteriores": True,
                        }],
                    }]
                }
            }
            (root / "output" / "dashboard_firewalls_cache.json").write_text(
                json.dumps(cache), encoding="utf-8"
            )
            (root / "output" / "dashboard_admins_cache.json").write_text("{}", encoding="utf-8")

            dashboard = build_security_dashboard(root)

            self.assertEqual(dashboard["firewall_availability_counts"]["offline"], 0)
            self.assertEqual(dashboard["firewall_availability_counts"]["inativo"], 0)
            self.assertNotIn("indisponivel", dashboard["firewall_counts"])
            self.assertNotIn("FW-INATIVO", dashboard["firewall_detail"])
            self.assertNotIn("FortiManager sem tunel", dashboard["firewall_licence_detail"])

    def test_checklist_license_kpis_use_filterable_statuses(self):
        source = (Path(__file__).parents[2] / "executar_tudo.py").read_text(encoding="utf-8")
        self.assertIn("replace(/^licence-/, '')", source)
        self.assertIn("row.dataset.status === normalizedAction", source)

    def test_checklist_does_not_render_inactive_counters(self):
        root = Path(__file__).parents[2]
        source = (root / "executar_tudo.py").read_text(encoding="utf-8")
        security_source = (root / "dashboard_security_sections.py").read_text(encoding="utf-8")

        self.assertNotIn("<span>Inativos</span>", source)
        self.assertNotIn("<span>Com inativo</span>", source)
        self.assertNotIn('(\"Inativos\", fw_availability_counts', security_source)
        self.assertNotIn('(\"Indisponíveis\", fw_counts', security_source)
        self.assertNotIn('(\"Consulta indisponível\", fw_reg_counts', security_source)
        self.assertIn("linksOffline: count(totals, 'links_offline')", source)
        self.assertNotIn('status_link = "offline"', source)

    def test_unavailable_admin_query_is_not_counted_as_change_or_ok(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "output").mkdir()
            (root / "estrutura_regionais.json").write_text(
                json.dumps({"regionais": {"REG_TESTE": {"nome": "REG_TESTE"}}}),
                encoding="utf-8",
            )
            (root / "output" / "dashboard_firewalls_cache.json").write_text(
                json.dumps({"firewalls_por_regional": {}}), encoding="utf-8"
            )
            (root / "output" / "dashboard_admins_cache.json").write_text(
                json.dumps({
                    "dispositivos": {
                        "FGT_REGTESTE": {
                            "nome": "FGT_REGTESTE",
                            "tipo": "fortigate",
                            "admins": ["admin", "admin.orquisa"],
                            "novos": [],
                            "removidos": [],
                            "consulta_indisponivel": True,
                            "motivo": "resposta sem resultado",
                        }
                    }
                }),
                encoding="utf-8",
            )

            dashboard = build_security_dashboard(root)

            self.assertEqual(dashboard["admin_counts"]["indisponivel"], 1)
            self.assertEqual(dashboard["admin_counts"]["alerta"], 0)
            self.assertEqual(dashboard["admin_counts"]["ok"], 0)
            self.assertIn("Consulta indisponível", dashboard["admin_detail"])


if __name__ == "__main__":
    unittest.main()
