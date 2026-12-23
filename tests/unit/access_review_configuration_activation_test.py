from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import activate_access_review_configuration as activation
from tests.unit import access_review_configuration_cutover_test as fixture_module


class ConfigurationActivationTest(unittest.TestCase):
    def setUp(self):
        fixture=fixture_module.ConfigurationCutoverTest(methodName='runTest');fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture=fixture
        self.repo,self.model,self.bundle,self.root=fixture.repo,fixture.model,fixture.bundle,fixture.root
        self.path=self.root/'configuracoes-corte.json'
        activation.core.freeze(self.path,self.bundle)

    def initialized(self):activation.core.apply(self.repo,self.bundle,verify_source=lambda:True)

    def test_review_checks_retained_native_sql_and_full_live_source_without_rehearsing(self):
        self.initialized()
        self.repo.save(self.bundle['master'],expected_revision=1)
        self.repo.save(self.bundle['master'],expected_revision=2)
        retained=self.root/'access-review-config-final-rehearsal-20261223_085841_863'/'configuracoes-corte.json'
        retained.parent.mkdir();activation.core.freeze(retained,self.bundle)
        with self.fixture.selection_scope(),patch.object(activation,'private_source',side_effect=lambda p,k:Path(p)), \
                patch.object(activation,'schema',return_value='presente'), \
                patch.object(activation.consumers,'committed_repository',return_value=self.repo) as proof, \
                patch.object(activation.core,'live_bundle',return_value=self.bundle):
            self.model.statements.clear()
            self.assertEqual(activation.review(retained,self.repo),self.bundle)
        proof.assert_called_once_with('sentinel_access_review_config_rehearsal_20261223_085841_863')
        self.assertFalse(any(query.startswith(('INSERT','UPDATE','DELETE')) for query in self.model.statements))

    def test_review_rejects_changed_private_value_even_with_same_public_digest(self):
        self.initialized()
        self.repo.save(self.bundle['master'],expected_revision=1)
        self.repo.save(self.bundle['master'],expected_revision=2)
        changed=deepcopy(self.bundle);changed['master']['linux']['zabbix_url']='https://OTHER_PRIVATE'
        self.assertEqual(activation.repository.public_digest(changed['master']),
                         activation.repository.public_digest(self.bundle['master']))
        retained=self.root/'access-review-config-final-rehearsal-20261223_085841_863'/'configuracoes-corte.json'
        retained.parent.mkdir();activation.core.freeze(retained,self.bundle)
        with self.fixture.selection_scope(),patch.object(activation,'private_source',side_effect=lambda p,k:Path(p)), \
                patch.object(activation,'schema',return_value='presente'), \
                patch.object(activation.consumers,'committed_repository',return_value=self.repo), \
                patch.object(activation.core,'live_bundle',return_value=changed):
            with self.assertRaises(activation.repository.ConfigurationStoreError):activation.review(retained,self.repo)

    def test_review_only_allows_bookkeeping_revision_to_advance_without_changing_inputs(self):
        self.initialized()
        self.repo.save(self.bundle['master'],expected_revision=1)
        self.repo.save(self.bundle['master'],expected_revision=2)
        retained=self.root/'access-review-config-final-rehearsal-20261223_085841_863'/'configuracoes-corte.json'
        retained.parent.mkdir();activation.core.freeze(retained,self.bundle)
        current=deepcopy(self.bundle);current['metadata']['revision']+=1
        with self.fixture.selection_scope(),patch.object(activation,'private_source',side_effect=lambda p,k:Path(p)), \
                patch.object(activation,'schema',return_value='presente'), \
                patch.object(activation.consumers,'committed_repository',return_value=self.repo), \
                patch.object(activation.core,'live_bundle',return_value=current):
            self.assertEqual(activation.review(retained,self.repo),current)
            current['metadata']['jobs'][0][1]='failed'
            with self.assertRaises(activation.repository.ConfigurationStoreError):activation.review(retained,self.repo)

    def test_readonly_resume_checks_committed_load_without_repeating_inserts_or_flags(self):
        self.initialized()
        self.model.statements.clear()
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(activation.history_storage,'enabled',return_value=True), \
                patch.object(activation.repository,'AccessReviewConfigurationRepository',return_value=self.repo), \
                patch.object(activation,'private_source',side_effect=lambda p,k:Path(p)), \
                patch.object(activation,'schema',return_value='presente'), \
                patch.object(activation.core,'apply') as apply,patch.object(activation.core,'select') as select, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(activation.main(['--check-database','--source',str(self.path)]),0)
        self.assertTrue(json.loads(output.getvalue())['conteudo_integral_confere_com_copia'])
        apply.assert_not_called();select.assert_not_called()
        self.assertFalse(any(query.startswith(('INSERT','UPDATE','DELETE')) for query in self.model.statements))

    def test_missing_or_partial_schema_does_not_look_initialized(self):
        class Cursor:
            def __init__(self,row):self.row=row
            def execute(self,*args):pass
            def fetchone(self):return self.row
        self.assertEqual(activation.schema(Cursor((False,False,False,False))),'ausente')
        for row in ((True,False,False,False),(True,True,True,False),(1,True,True,True)):
            with self.assertRaises(activation.repository.ConfigurationStoreError):activation.schema(Cursor(row))

    def test_failed_commit_cannot_be_resumed_as_complete_load(self):
        self.model.fail_commit=True
        with self.assertRaises(activation.repository.ConfigurationStoreError):
            activation.core.apply(self.repo,self.bundle,verify_source=lambda:True)
        self.model.fail_commit=False
        with patch.object(activation,'schema',return_value='presente'), \
                patch.object(activation,'private_source',side_effect=lambda p,k:Path(p)):
            with self.assertRaises(activation.repository.ConfigurationStoreError):
                activation.check_database(self.repo,source=self.path)
        self.assertIsNone(self.model.row)
        self.assertEqual(self.model.executions,{})

    def test_mutation_without_stop_acknowledgement_never_writes(self):
        for mode in ('--capture','--apply','--select'):
            with patch('scripts.database.postgresql_backup.runtime_guard'), \
                    patch.object(activation.history_storage,'enabled',return_value=True), \
                    patch.object(activation.repository,'AccessReviewConfigurationRepository',return_value=self.repo), \
                    patch.object(activation,'require_stopped') as stop,patch.object(activation.core,'apply') as write, \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(activation.main([mode,'--source',str(self.path)]),1)
            stop.assert_not_called();write.assert_not_called()
            self.assertFalse(json.loads(output.getvalue())['carga_pode_ter_sido_tentada'])

    def test_guarded_apply_loads_atomically_and_checks_stopped_writers_again(self):
        with self.fixture.selection_scope(),patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(activation.history_storage,'enabled',return_value=True), \
                patch.object(activation.repository,'AccessReviewConfigurationRepository',return_value=self.repo), \
                patch.object(activation,'require_stopped') as stop, \
                patch.object(activation,'load',return_value=self.bundle), \
                patch.object(activation,'source_equal',return_value=True), \
                patch.object(activation,'schema',return_value='presente'),redirect_stdout(io.StringIO()) as output:
            self.assertEqual(activation.main(['--apply','--source',str(self.path),'--writers-stopped']),0)
        self.assertEqual(stop.call_count,3)
        self.assertTrue(json.loads(output.getvalue())['commit_executado'])
        self.assertTrue(json.loads(output.getvalue())['json_operacional_lido'])
        self.assertEqual(len(self.model.executions),2)

    def test_readonly_database_check_never_loads_source_when_no_copy_requested(self):
        self.initialized()
        with patch.object(activation,'schema',return_value='presente'), \
                patch.object(activation,'load') as source,patch.object(activation.storage,'enabled',return_value=True):
            # This fixture supplies the GROUP BY contract without opening JSON.
            original=fixture_module.Cursor.execute
            def execute(cursor,query,params=None):
                if query.startswith('SELECT origem_tipo,count(*)'):
                    cursor.result=[('legacy_copy',1),('legacy_missing',1)]
                else:original(cursor,query,params)
            with patch.object(fixture_module.Cursor,'execute',execute):
                report=activation.check_database(self.repo,require_selected=True)
        source.assert_not_called()
        self.assertFalse(report['json_operacional_lido'])
        self.assertTrue(report['backend_selecionado'])

    def test_partial_flags_are_only_accepted_if_exact_and_source_unchanged(self):
        with self.fixture.selection_scope():
            storage=activation.storage
            storage.REQUIRED_PATH.write_bytes(b'{"version":1}')
            activation.compatible_flags()
            with self.assertRaises(activation.repository.ConfigurationStoreError):activation.compatible_flags(absent=True)
            storage.CONFIG_PATH.write_bytes(b'{"backend":"json"}')
            with self.assertRaises(activation.repository.ConfigurationStoreError):activation.compatible_flags()
            self.assertEqual(storage.CONFIG_PATH.read_bytes(),b'{"backend":"json"}')

    def test_resume_does_not_use_selected_json_as_runtime_fallback(self):
        self.initialized()
        with self.fixture.selection_scope(),patch.object(activation,'private_source',side_effect=lambda p,k:Path(p)), \
                patch.object(activation.core,'live_bundle',return_value=self.bundle) as read:
            activation.storage.REQUIRED_PATH.write_bytes(b'{"version":1}')
            self.assertTrue(activation.source_equal(self.repo,self.path,self.bundle))
        self.assertFalse(read.call_args.kwargs['require_legacy'])

    def test_private_source_refuses_public_or_wrong_domain_location(self):
        with self.assertRaises(activation.repository.ConfigurationStoreError):activation.private_source(self.path,'cutover')

    def test_failure_output_sanitizes_exception_and_does_not_claim_commit(self):
        with patch('scripts.database.postgresql_backup.runtime_guard',side_effect=RuntimeError('PRIVATE_PASSWORD')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(activation.main(['--apply','--source',str(self.path),'--writers-stopped']),1)
        self.assertNotIn('PRIVATE',output.getvalue())
        self.assertFalse(json.loads(output.getvalue())['carga_pode_ter_sido_tentada'])

    def test_wrapper_keeps_load_and_ddl_out_of_resume_branch_and_copies_existing_acl(self):
        script=(activation.ROOT/'scripts/database/activate_access_review_configuration.ps1').read_text()
        begin=script.index("    if (-not $Retomar) {\n        $stage = 'copia_congelada'")
        end=script.index('    # Resume never calls --apply:',begin)
        self.assertIn("'--apply'",script[begin:end])
        self.assertIn('foreach ($ddl in $ddls)',script[begin:end])
        self.assertNotIn("'--apply'",script[end:])
        self.assertIn("Set-Acl -LiteralPath $required",script)
        self.assertIn("instance\\access-review-sql-only.json",script)
        self.assertIn("instance\\access-review-storage.json",script)
        self.assertIn('$taskDisabled -and -not $loadAttempted',script)
        self.assertNotIn('Remove-Item',script)
        self.assertNotIn('dropdb',script.lower())


if __name__=='__main__':unittest.main()
