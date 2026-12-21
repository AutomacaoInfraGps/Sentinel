from contextlib import redirect_stdout
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.database import audit_primary_persistence as audit


class PrimaryPersistenceAuditTest(unittest.TestCase):
    def adapter(self, name, *, enabled=True, checked=None):
        spec = audit.DOMAINS[name]
        storage_name, migration_name, class_name, confirmation = spec
        checked = checked if checked is not None else {confirmation: True, 'revisao': 1}
        store = SimpleNamespace(enabled=Mock(return_value=enabled), check_database=Mock(return_value=checked))
        repo = Mock()
        repo.read_projection.return_value = (SimpleNamespace(revision=7, payload={'PRIVATE': {}}),
                                             {('zabbix', 'PRIVATE'): 'PRIVATE'})
        factory = Mock(return_value=repo)
        migration = SimpleNamespace(repository=SimpleNamespace(**({class_name: factory} if class_name else {})),
                                    inspect=Mock(return_value=checked), inspect_database=Mock(return_value=checked),
                                    check=Mock(return_value=checked))
        modules = {'services.' + storage_name: store,
                   'scripts.database.migrate_' + str(migration_name): migration}
        return spec, store, migration, repo, modules

    def test_all_fixed_adapters_confirm_sql_without_invoking_cli_or_collectors(self):
        self.assertEqual(len(audit.DOMAINS), 16)
        for name in audit.DOMAINS:
            with self.subTest(domain=name):
                spec, store, migration, repo, modules = self.adapter(name)
                with patch.object(audit, 'import_module', side_effect=modules.__getitem__):
                    result = audit.inspect_domain(name, spec)
                self.assertTrue(result['estado_sql_confirmado'])
                self.assertTrue(result['postgresql_acessado'])
                self.assertFalse(result['fallback_local_permitido'])
                if name == 'cadastro_vms':
                    migration.inspect.assert_called_once_with(repo, check_credentials=False)
                elif name in ('jobs_tentativas_rascunhos_firmware', 'fila_historico_revisao_acessos'):
                    migration.check.assert_called_once_with(repo)
                    migration.inspect_database.assert_not_called()
                elif name == 'observacoes_switches':
                    repo.read_projection.assert_called_once_with()
                    migration.inspect_database.assert_not_called()
                elif name == 'marcas_notificacoes':
                    store.check_database.assert_called_once_with()
                else:
                    migration.inspect_database.assert_called_once_with(repo)

    def test_missing_backend_does_not_open_repository(self):
        spec, store, migration, repo, modules = self.adapter('vpns', enabled=False)
        with patch.object(audit, 'import_module', side_effect=modules.__getitem__) as imports:
            result = audit.inspect_domain('vpns', spec)
        self.assertFalse(result['postgresql_acesso_tentado'])
        self.assertFalse(result['estado_sql_confirmado'])
        self.assertEqual(imports.call_count, 1)

    def test_access_review_uses_existing_sql_check_and_exports_only_counts(self):
        name = 'fila_historico_revisao_acessos'
        checked = {'autoridade_inicializada': True, 'relatorio_sql_validado': True,
                   'jobs': 9, 'execucoes': 5, 'revisao': 1, 'payload': 'PRIVATE_VALUE'}
        spec, store, migration, repo, modules = self.adapter(name, checked=checked)
        with patch.object(audit, 'import_module', side_effect=modules.__getitem__):
            report = audit.inspect_domain(name, spec)
        migration.check.assert_called_once_with(repo)
        migration.inspect_database.assert_not_called()
        self.assertTrue(report['estado_sql_confirmado'])
        self.assertEqual(report['contagens'], {'jobs': 9, 'execucoes': 5, 'revisao': 1})
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_failure_is_sanitized_and_never_claims_success(self):
        spec, store, migration, repo, modules = self.adapter('vpns')
        error = RuntimeError('PASSWORD_PRIVATE SQL_PRIVATE')
        error.code = 'SECRET_PRIVATE'
        migration.inspect_database.side_effect = error
        with patch.object(audit, 'import_module', side_effect=modules.__getitem__):
            result = audit.inspect_domain('vpns', spec)
        self.assertFalse(result['estado_sql_confirmado'])
        self.assertIsNone(result['postgresql_acessado'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_unknown_fields_never_reach_output_and_checks_must_pass(self):
        checked = {'autoridade_inicializada': True, 'relatorio_sql_validado': False,
                   'registros': 0, 'host': 'PRIVATE', 'sources': {'PRIVATE': 'SECRET'}}
        spec, store, migration, repo, modules = self.adapter('certificados', checked=checked)
        with patch.object(audit, 'import_module', side_effect=modules.__getitem__):
            result = audit.inspect_domain('certificados', spec)
        self.assertFalse(result['estado_sql_confirmado'])
        self.assertEqual(result['contagens'], {'registros': 0})
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_uninitialized_authority_and_invalid_count_fail(self):
        for checked in ({'autoridade_inicializada': False},
                        {'autoridade_inicializada': True, 'revisao': True},
                        {'autoridade_inicializada': True, 'registros': 'PRIVATE'}):
            spec, store, migration, repo, modules = self.adapter('certificados', checked=checked)
            with patch.object(audit, 'import_module', side_effect=modules.__getitem__):
                self.assertFalse(audit.inspect_domain('certificados', spec)['estado_sql_confirmado'])

    def test_consolidation_continues_after_failure_and_excludes_shared_excel(self):
        def result(name, spec):
            success = name != 'vpns'
            return {'estado_sql_confirmado': success, 'postgresql_acesso_tentado': True,
                    'postgresql_acessado': True if success else None}
        with patch.object(audit, 'allowed_runtime', return_value=True), \
                patch.object(audit, 'inspect_domain', side_effect=result) as inspect:
            report = audit.audit()
        self.assertEqual(inspect.call_count, 16)
        self.assertEqual(report['dominios_confirmados'], 15)
        self.assertEqual(report['dominios_a_verificar'], ['vpns'])
        self.assertNotIn('contatos_sla', report['persistencias'])
        self.assertFalse(report['todos_dominios_do_escopo_confirmados'])
        self.assertEqual(report['excecoes_de_escopo']['contatos_sla']['fonte_principal'], 'excel_compartilhado')
        self.assertEqual(set(report['excecoes_de_escopo']), {'contatos_sla', 'credenciais_e_referencias_dpapi'})
        self.assertIn('jobs_tentativas_rascunhos_firmware', report['persistencias'])
        self.assertIn('fila_historico_revisao_acessos', report['persistencias'])
        self.assertNotIn('jobs_tentativas_rascunhos_firmware', report['pendencias_migracao_fora_dos_dominios_conferidos'])
        self.assertTrue(report['somente_sla_e_credenciais_sao_excecoes_autorizadas'])
        self.assertFalse(report['snapshot_atomico_entre_dominios'])

    def test_runtime_guard_precedes_imports_and_sql(self):
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(audit, 'import_module') as imports, redirect_stdout(StringIO()):
            self.assertEqual(audit.main(['--check-database']), 1)
            with self.assertRaises(ValueError):
                audit.audit()
        imports.assert_not_called()

    def test_cli_exit_code_requires_all_domains_and_explicit_sql_option(self):
        for confirmed in (True, False):
            with patch.object(audit, 'allowed_runtime', return_value=True), \
                    patch.object(audit, 'audit', return_value={'todos_dominios_do_escopo_confirmados': confirmed}), \
                    redirect_stdout(StringIO()):
                self.assertEqual(audit.main(['--check-database']), 0 if confirmed else 1)
        with patch.object(audit, 'audit') as inspect, patch('sys.stderr', StringIO()):
            with self.assertRaises(SystemExit):
                audit.main([])
        inspect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
