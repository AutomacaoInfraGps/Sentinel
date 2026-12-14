from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import audit_switch_metadata as audit
from scripts.database import audit_readers as consolidated
from services.switch_metadata_repository import SwitchMetadataRepository, SwitchMetadataError
from tests.unit.switch_metadata_repository_test import Model, sample


class SwitchMetadataPrimaryAuditTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = SwitchMetadataRepository(connection_factory=self.db.connection)
        self.repo.initialize(sample())
        self.db.calls.clear()
        self.enterContext(patch.object(audit, 'allowed_runtime', return_value=True))
        self.enabled = self.enterContext(patch.object(audit.storage, 'enabled', return_value=True))
        self.factory = self.enterContext(patch.object(audit, 'SwitchMetadataRepository', return_value=self.repo))

    def test_configuration_only_never_opens_sql_or_claims_confirmed_sql(self):
        result = audit.inspect_metadata()
        self.assertTrue(result['configuracao_confirmada'])
        self.assertEqual(result['backend'], 'postgresql_exclusivo')
        self.assertIsNone(result['estado_sql_confirmado'])
        self.assertFalse(result['postgresql_acesso_tentado'])
        self.factory.assert_not_called()

    def test_read_only_sql_audit_returns_only_counts_and_revision_not_payload(self):
        before = deepcopy(self.db.row)
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No source files')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            result = audit.inspect_metadata(check_database=True)
        self.assertTrue(result['estado_sql_confirmado'])
        self.assertEqual(result['revisao'], 1)
        self.assertEqual(result['registros_metadados'], 3)
        self.assertEqual(result['cores_declarados'], 1)
        self.assertFalse(result['cadastro_json_lido'])
        self.assertFalse(result['arquivos_modificados'])
        self.assertFalse(result['fallback_json_permitido'])
        self.assertEqual(self.db.calls, [True])
        self.assertEqual(self.db.row, before)
        for value in ('PRIVATE_HOST', 'hostid:17', 'manual model', 'rack', 'LEGACY_KEY'):
            self.assertNotIn(value, json.dumps(result))

    def test_disabled_or_invalid_configuration_never_queries_sql(self):
        for value in (False, SwitchMetadataError()):
            if value is False:
                self.enabled.return_value = False
                self.enabled.side_effect = None
            else:
                self.enabled.side_effect = value
            result = audit.inspect_metadata(check_database=True)
            self.assertFalse(result['estado_sql_confirmado'])
            self.assertFalse(result['postgresql_acesso_tentado'])
        self.factory.assert_not_called()

    def test_wrong_runtime_refuses_config_and_sql_access(self):
        with patch.object(audit, 'allowed_runtime', return_value=False):
            result = audit.inspect_metadata(check_database=True)
        self.assertFalse(result['configuracao_confirmada'])
        self.enabled.assert_not_called()
        self.factory.assert_not_called()

    def test_missing_authority_and_failed_reads_do_not_confirm_empty_or_export_errors(self):
        for error in (SwitchMetadataError('nao_inicializado'), RuntimeError('PRIVATE_SQL_DETAIL')):
            with patch.object(self.repo, 'read', side_effect=error):
                result = audit.inspect_metadata(check_database=True)
            self.assertFalse(result['estado_sql_confirmado'])
            self.assertTrue(result['postgresql_acesso_tentado'])
            self.assertIsNone(result['postgresql_acessado'])
            self.assertNotIn('registros_metadados', result)
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_explicit_initialized_empty_authority_is_valid(self):
        self.db.row = (1, 5, {})
        result = audit.inspect_metadata(check_database=True)
        self.assertTrue(result['estado_sql_confirmado'])
        self.assertEqual(result['registros_metadados'], 0)
        self.assertEqual(result['revisao'], 5)

    def test_cli_exit_code_reflects_sql_confirmation(self):
        for failure in (False, True):
            with patch.object(self.repo, 'read', side_effect=SwitchMetadataError() if failure else None,
                              return_value=self.repo.read()), \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                status = audit.main(['--check-database'])
            self.assertEqual(status, 1 if failure else 0)
            self.assertEqual(json.loads(output.getvalue())['estado_sql_confirmado'], not failure)


class SwitchMetadataConsolidatedAuditTest(unittest.TestCase):
    def primary(self, confirmed=True):
        return {'estado_sql_confirmado': confirmed, 'postgresql_acessado': True,
                'postgresql_acesso_tentado': True}

    def test_default_consolidation_keeps_seventeen_readers_and_never_inspects_metadata_sql(self):
        with patch.object(consolidated, 'inspect_reader', return_value={'prontidao_confirmada': True}), \
                patch.object(audit, 'inspect_metadata') as inspect:
            result = consolidated.audit_readers()
        self.assertEqual(result['leitores_verificados'], 17)
        self.assertFalse(result['postgresql_acessado'])
        self.assertNotIn('persistencias_primarias', result)
        inspect.assert_not_called()

    def test_explicit_sql_option_keeps_persistence_separate_from_reader_telemetry(self):
        for readers_ready, sql_confirmed in ((True, True), (True, False), (False, True)):
            with patch.object(consolidated, 'inspect_reader', return_value={'prontidao_confirmada': readers_ready}), \
                    patch.object(audit, 'inspect_metadata', return_value=self.primary(sql_confirmed)) as inspect:
                result = consolidated.audit_readers(check_switch_metadata=True)
            inspect.assert_called_once_with(check_database=True)
            self.assertEqual(result['todos_dominios_conferidos'], readers_ready and sql_confirmed)
            self.assertEqual(result['leitores_verificados'], 17)
            self.assertIn('metadados_switches', result['persistencias_primarias'])
            self.assertTrue(result['migracao_integral_do_sentinel_nao_afirmada'])

    def test_cli_option_and_exit_status_include_primary_persistence_result(self):
        for confirmed in (False, True):
            report = {'todos_leitores_prontos': True, 'todos_dominios_conferidos': confirmed}
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(consolidated, 'audit_readers', return_value=report) as inspect, \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(consolidated.main(['--check-switch-metadata']), 0 if confirmed else 1)
            inspect.assert_called_once_with(check_switch_metadata=True)


if __name__ == '__main__':
    unittest.main()
