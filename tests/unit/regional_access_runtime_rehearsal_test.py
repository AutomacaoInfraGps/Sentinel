from pathlib import Path
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import rehearse_regional_access_consumers as rehearsal
from services.regional_access_repository import RegionalAccessError, RegionalAccessRepository
from tests.unit.regional_access_repository_test import Model


class RegionalAccessRuntimeRehearsalTest(unittest.TestCase):
    def checkpoint_model(self):
        model = Model()
        repo = RegionalAccessRepository(connection_factory=model.connection)
        class Paused(Exception): pass
        def progress(stage):
            if stage == 'edicao_vinculo':
                raise Paused()
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', return_value=[]):
            with self.assertRaises(Paused):
                rehearsal.exercise(repo, Path(directory), progress=progress)
        self.assertEqual(model.row[1], 5)
        model.statements.clear()
        return model, repo

    def test_real_consumer_flows_with_transactional_model(self):
        model = Model()
        repo = RegionalAccessRepository(connection_factory=model.connection)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', return_value=[]):
            result = rehearsal.exercise(repo, Path(directory))
        self.assertTrue(result['auditoria_e_vinculos_na_mesma_revisao'])
        self.assertTrue(result['disputa_entre_conexoes_conferida'])
        self.assertTrue(result['falha_de_auditoria_preserva_estado'])
        self.assertTrue(result['outras_tabelas_preservadas'])
        self.assertEqual(result['revisao_final'], 7)

    def test_other_table_change_fails_rehearsal(self):
        repo = RegionalAccessRepository(connection_factory=Model().connection)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', side_effect=[[], [
                    {'schema':'operacional','table':'OTHER','rows':1}]]):
            with self.assertRaises(RegionalAccessError): rehearsal.exercise(repo, Path(directory))

    def test_existing_authority_is_never_overwritten(self):
        model = Model()
        repo = RegionalAccessRepository(connection_factory=model.connection)
        repo.initialize(rehearsal.synthetic_payload())
        before = model.row
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(RegionalAccessError):
            rehearsal.exercise(repo, Path(directory))
        self.assertEqual(model.row, before)

    def test_production_or_different_isolate_rejected_before_connect(self):
        for name in ('sentinel', 'postgres', 'sentinel_restorecheck_20261221',
                     'sentinel_regional_access_rehearsal_20261221_164001_215;DROP'):
            with self.assertRaises(RegionalAccessError): rehearsal.isolated_repository(name)

    def test_resume_revision_five_does_not_repeat_initialization_or_audits(self):
        model, repo = self.checkpoint_model()
        stages = []
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', return_value=[]):
            result = rehearsal.exercise(repo, Path(directory), resume_revision=5, progress=stages.append)
        self.assertEqual(result['revisao_final'], 7)
        self.assertEqual(result['retomado_da_revisao'], 5)
        self.assertTrue(result['checkpoint_integral_validado'])
        self.assertFalse(any(q.startswith('INSERT') for q in model.statements))
        self.assertNotIn('inicializacao_sintetica', stages)
        self.assertNotIn('adicao_vinculo', stages)
        self.assertNotIn('restauracao_vinculo', stages)
        self.assertEqual([event['action'] for event in model.row[2]['audit']['events']],
                         ['add', 'delete', 'restore', 'update'])

    def test_resume_rejects_other_revisions_without_sql_writes(self):
        model, repo = self.checkpoint_model()
        payload = model.row[2]
        for revision in (1, 4, 6, 7):
            model.row = (1, revision, payload)
            model.statements.clear()
            with tempfile.TemporaryDirectory() as directory, self.assertRaises(RegionalAccessError):
                rehearsal.exercise(repo, Path(directory), resume_revision=5)
            self.assertFalse(any(q.startswith(('INSERT', 'UPDATE')) for q in model.statements))

    def test_resume_checks_full_actor_and_binding_data_not_partial_digest(self):
        model, repo = self.checkpoint_model()
        baseline = deepcopy(model.row[2])
        variants = []
        for field in ('actor', 'actor_display', 'source_ip'):
            value = deepcopy(baseline)
            value['audit']['events'][0][field] = 'PRIVATE_CHANGED_VALUE'
            variants.append(value)
        value = deepcopy(baseline); value['audit']['events'].reverse(); variants.append(value)
        value = deepcopy(baseline); value['base'][rehearsal.GROUP].append('PRIVATE_EXTRA'); variants.append(value)
        value = deepcopy(baseline); value['mappings']['excluded'][rehearsal.GROUP] = [rehearsal.A]; variants.append(value)
        value = deepcopy(baseline); value['discovered']['groups'][rehearsal.GROUP]['approved_regional'] = rehearsal.D; variants.append(value)
        value = deepcopy(baseline); value['audit']['updated_at'] = 'invalid'; variants.append(value)
        value = deepcopy(baseline); value['discovered']['groups'][rehearsal.GROUP]['approved_at'] = 'invalid'; variants.append(value)
        for payload in variants:
            model.row = (1, 5, payload)
            model.statements.clear()
            with tempfile.TemporaryDirectory() as directory, self.assertRaises(RegionalAccessError):
                rehearsal.exercise(repo, Path(directory), resume_revision=5)
            self.assertFalse(any(q.startswith(('INSERT', 'UPDATE')) for q in model.statements))
            self.assertEqual(model.row[2], payload)

    def test_new_revision_between_validation_and_edit_is_not_replayed(self):
        model, repo = self.checkpoint_model()
        def progress(stage):
            if stage == 'edicao_vinculo':
                model.row = (1, 6, deepcopy(model.row[2]))
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', return_value=[]):
            with self.assertRaises(RegionalAccessError):
                rehearsal.exercise(repo, Path(directory), resume_revision=5, progress=progress)
        self.assertEqual(model.row[1], 6)
        self.assertEqual(len(model.row[2]['audit']['events']), 3)
        self.assertFalse(any(q.startswith(('INSERT', 'UPDATE')) for q in model.statements))

    def test_edit_failure_reports_precise_stage_and_preserves_checkpoint(self):
        model, repo = self.checkpoint_model()
        before = deepcopy(model.row)
        stages = []
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(rehearsal.migration, 'fingerprint', return_value=[]), \
                patch.object(repo, 'save', side_effect=RegionalAccessError()):
            with self.assertRaises(RegionalAccessError):
                rehearsal.exercise(repo, Path(directory), resume_revision=5, progress=stages.append)
        self.assertEqual(stages[-1], 'edicao_vinculo')
        self.assertEqual(model.row, before)

    def test_diagnostic_keeps_sqlstate_without_messages(self):
        class SyntheticTimeout(Exception): sqlstate = '57014'
        try:
            try:
                raise SyntheticTimeout('PRIVATE_QUERY_AND_SECRET')
            except SyntheticTimeout:
                raise RegionalAccessError() from None
        except RegionalAccessError as error:
            result = rehearsal.diagnostic(error)
        self.assertEqual(result[-1]['sqlstate'], '57014')
        self.assertNotIn('PRIVATE', json.dumps(result))
        error = SyntheticTimeout('PRIVATE'); error.sqlstate = 'PRIVATE_LONG_VALUE'
        self.assertIsNone(rehearsal.diagnostic(error)[0]['sqlstate'])

    def test_cli_reports_inner_stage_without_private_exception_message(self):
        def fail(repo, root, *, resume_revision, progress):
            self.assertEqual(resume_revision, 5)
            progress('conferencia_edicao_e_auditoria')
            raise RuntimeError('PRIVATE_PAYLOAD_OR_CREDENTIAL')
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); (root/'instance').mkdir()
            with patch.object(rehearsal, 'ROOT', root), \
                    patch('scripts.database.postgresql_backup.runtime_guard'), \
                    patch.object(rehearsal, 'isolated_repository', return_value=object()), \
                    patch.object(rehearsal, 'exercise', side_effect=fail), redirect_stdout(output):
                code = rehearsal.main(['--database', 'synthetic', '--resume-revision', '5'])
        self.assertEqual(code, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report['etapa'], 'conferencia_edicao_e_auditoria')
        self.assertEqual(report['diagnostico'], [{'tipo':'RuntimeError','sqlstate':None}])
        self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
