import json
from pathlib import Path
from unittest.mock import patch
import unittest

import coleta_dados_acraby
from core.secret_store import SecretNotFoundError


class SecureRegionalConsumersTests(unittest.TestCase):
    def test_consolidated_collector_uses_secure_regional_manager(self):
        source = Path("executar_tudo.py").read_text(encoding="utf-8")
        function_source = source.split(
            "def _carregar_servidores_da_estrutura():", 1
        )[1].split("def _carregar_servidores_configurados():", 1)[0]

        self.assertIn("GerenciadorRegionais", function_source)
        self.assertNotIn("json.loads", function_source)
        self.assertNotIn("read_text", function_source)

    @patch("coleta_dados_acraby.subprocess.run")
    def test_certificate_collector_keeps_password_out_of_command_line(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps({"Subject": "CN=example"})
        run.return_value.stderr = ""
        secret = "SYNTHETIC_COMMAND_LINE_SECRET"

        coleta_dados_acraby.run_remote_powershell(
            "server.example", "operator", secret, "Get-Item Env:TEMP"
        )

        args, kwargs = run.call_args
        command = " ".join(args[0])
        self.assertNotIn(secret, command)
        self.assertNotIn("operator", command)
        self.assertIn(secret, kwargs["input"])
        self.assertTrue(kwargs["text"])

    @patch("coleta_dados_acraby.JsonSecretStore")
    def test_certificate_collector_loads_both_values_from_dedicated_vault_entries(self, vault):
        username_ref = coleta_dados_acraby.USERNAME_REFERENCE
        password_ref = coleta_dados_acraby.PASSWORD_REFERENCE
        vault.return_value.get_many.return_value = {
            username_ref: " EXAMPLE\\collector ",
            password_ref: " synthetic password ",
        }

        self.assertEqual(
            coleta_dados_acraby.load_credentials(),
            {"username": "EXAMPLE\\collector", "password": " synthetic password "},
        )
        vault.return_value.get_many.assert_called_once_with((username_ref, password_ref))

    @patch("coleta_dados_acraby.log_error")
    @patch("coleta_dados_acraby.run_remote_powershell")
    @patch("coleta_dados_acraby.JsonSecretStore")
    def test_certificate_collector_stops_when_vault_entry_is_missing(self, vault, remote, log):
        vault.return_value.get_many.side_effect = SecretNotFoundError("TEST_INTERNAL_DETAIL")
        with patch("builtins.print") as printed, self.assertRaises(SystemExit) as exit_info:
            coleta_dados_acraby.main()
        self.assertEqual(exit_info.exception.code, 1)
        remote.assert_not_called()
        self.assertIn("cofre", log.call_args.args[0])
        self.assertNotIn("TEST_INTERNAL_DETAIL", printed.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
