"""Integracao AD V2 com dados sinteticos, sem AD, cofre ou GUI."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from zipfile import ZipFile
from unittest.mock import patch

from services.access_review_v1 import ad_v2
from services.access_review_v1.documents import build_documents_zip
from services.access_review_v1.recovery import preserve_evidence, prepare_recovery, recovery_available
from services.access_review_v1.runner import run_access_review
from services.access_review_v1.settings import configuration_diagnostics

spec = importlib.util.spec_from_file_location('v2_fixture', Path(ad_v2.__file__).parent / 'automation/ad_v2/Testar-RevisaoAD.py')
fixture_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture_module)


class AdV2IntegrationTest(unittest.TestCase):
    def test_bot_account_is_forwarded_without_forwarding_service_secrets(self):
        from services.access_review_v1.runner import _child_environment
        with patch.dict(os.environ, {'SENTINEL_AD_BOT_ACCOUNT': r'TESTE\bot.exemplo',
                                    'SENTINEL_AD_LOCAL_GPO_ID': '11111111-1111-1111-1111-111111111111',
                                    'SECRET_KEY': 'test-only-not-forwarded'}, clear=True):
            environment = _child_environment(Path('instancia-sintetica'))
        self.assertEqual(environment['SENTINEL_AD_BOT_ACCOUNT'], r'TESTE\bot.exemplo')
        self.assertEqual(environment['SENTINEL_AD_LOCAL_GPO_ID'], '11111111-1111-1111-1111-111111111111')
        self.assertNotIn('SECRET_KEY', environment)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='sentinel-ad-v2-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = self.root / 'config/auditorias.json'
        config.parent.mkdir()
        config.write_text(json.dumps({'areas': ['windows'], 'tentativas': 1, 'intervalo_segundos': 0,
                                      'remover_prints_apos_validacao': False}), encoding='utf-8')

    def collection(self, root=None, partial=False):
        root = root or self.root
        folder = ad_v2.output_dir(root) / 'AD-V2/20261104-120000-teste'
        (folder / 'evidencias').mkdir(parents=True, exist_ok=True)
        report = fixture_module.fixture()
        report['Execucao'].update(SomentePlanejamento=False, Resultado='COLETA_CONCLUIDA_NO_ESCOPO_REGIONAL')
        payload = fixture_module.png_fixture()
        (folder / 'evidencias/teste.png').write_bytes(payload)
        report['Controles'][0]['Capturas'] = [{'Arquivo': 'teste.png', 'SHA256': hashlib.sha256(payload).hexdigest()}]
        if partial:
            report['Falhas'] = [{'Etapa': 'CAPTURA', 'Alvo': 'grupo-teste', 'Codigo': 'ACESSO_NEGADO'}]
            report['Controles'][0]['ConsultaParcial'] = True
        path = folder / 'Coleta-Piloto.json'
        path.write_text(json.dumps(report), encoding='utf-8')
        return path

    def test_publish_documents_integrity_and_no_model_required(self):
        self.assertEqual(configuration_diagnostics(self.root, ['windows']), [])
        source = self.collection()
        original = source.read_bytes()
        result = ad_v2.publish(self.root, source)
        self.assertEqual(result['Estado'], ad_v2.SUCCESS)
        docs, _ = ad_v2.final_documents(self.root)
        self.assertEqual({p.name for p in docs}, set(ad_v2.OUTPUTS.values()))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(len(ad_v2.evidence_files(self.root)), 3)
        with self.assertRaises(ValueError):
            ad_v2.read_result(self.root, 2**63-1)
        docs[0].write_bytes(b'alterado')
        with self.assertRaises(ValueError):
            ad_v2.final_documents(self.root)

    def test_recovery_isolated_and_hash_protected(self):
        ad_v2.publish(self.root, self.collection())
        old, new = str(uuid4()), str(uuid4())
        preserve_evidence(self.root, old, 'windows')
        work = prepare_recovery(self.root, old, 'windows', new)
        result = ad_v2.publish(work, ad_v2.collection_source(work))
        self.assertEqual(result['Estado'], ad_v2.SUCCESS)
        self.assertTrue(recovery_available(self.root, old, 'windows', verify_hash=True))
        snapshot = self.root / 'runtime/e' / old.replace('-','') / 'w/h'
        next(p for p in ad_v2.evidence_files(snapshot) if p.suffix == '.png').write_bytes(b'alterada')
        self.assertFalse(recovery_available(self.root, old, 'windows', verify_hash=True))

    def run_fake(self, partial=False, output='ambos'):
        case = self
        class Process:
            def wait(self, timeout):
                ad_v2.publish(case.root, case.collection(partial=partial), output)
                return 2 if partial else 0
        def spawn(command, **options):
            self.assertNotIn('Bypass', command)
            self.assertNotIn('-NonInteractive', command)
            self.assertEqual(command[command.index('-SaidaAD') + 1], output)
            return Process()
        execution = str(uuid4())
        result = run_access_review('completa', audit_ids=['windows'], root=self.root,
                                   popen_factory=spawn, execution_id=execution, windows_output=output)
        with build_documents_zip(self.root, execution_id=execution, audit_ids=['windows']) as bundle:
            with ZipFile(bundle) as archive:
                expected = {'evidencias': {'Revisao-Acessos-AD.docx'}, 'xlsx': {'Usuarios-AD.xlsx'},
                            'ambos': set(ad_v2.OUTPUTS.values())}[output]
                self.assertEqual({Path(n).name for n in archive.namelist()}, expected)
        return result

    def test_runner_full_execution_and_download(self):
        self.assertTrue(self.run_fake()['success'])

    def test_runner_isolates_ad_before_resuming_the_native_process(self):
        from services.access_review_v1 import runner
        from unittest.mock import Mock
        from services.access_review_v1.attribution import manual_attribution
        events = []
        case = self
        class Process:
            context_path = None
            work_root = None
            def resume(self):
                events.append('resume')
            def wait(self, timeout):
                ad_v2.publish(self.work_root, case.collection(root=self.work_root), 'ambos')
                return 0
        def spawn(command, **options):
            process = Process()
            process.work_root = Path(options['env']['SENTINEL_ACCESS_REVIEW_HOME'])
            return process
        native = Mock(side_effect=spawn)
        guard = Mock(side_effect=lambda process: events.append('guard') or Mock())
        # O argumento explícito aponta para o mesmo Popen reconhecido no runner.
        # Nenhum logon ou processo externo é iniciado neste teste.
        with patch.object(runner, 'start_ad_service_process', native), \
             patch.object(runner, 'ProcessGuard', guard):
            result = runner.run_access_review('completa', audit_ids=['windows'], root=self.root,
                popen_factory=runner.subprocess.Popen, attribution=manual_attribution('TESTE\\pessoa'))
        self.assertTrue(result['success'])
        native.assert_called_once()
        self.assertEqual(events, ['guard', 'resume'])
        self.assertEqual(native.call_args.kwargs['env']['SENTINEL_ACCESS_REVIEW_REQUESTER'], 'TESTE\\pessoa')

    def test_local_servers_document_identity_summary_and_pending_state(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                source = self.collection()
                report = json.loads(source.read_text(encoding='utf-8'))
                control = report['Controles'][0]
                control.update(TipoEvidencia='servidor-local-usuarios', Titulo='Usuários locais',
                               Regional='Servidores locais — SRV-EXEMPLO | 192.0.2.10',
                               ServidorLocal={'Nome': 'SRV-EXEMPLO', 'IP': '192.0.2.10'})
                report['ColetaServidoresLocais'] = {
                    'Estado': 'COM_PENDENCIAS' if pending else 'CONCLUIDO',
                    'Servidores': [{'Estado': 'CONSULTADO_COM_AVISOS' if pending else 'CONSULTADO'}],
                    'Avisos': [{'Etapa': 'WINRM_SERVIDORES', 'Alvo': 'SRV-EXEMPLO',
                                'Codigo': 'ADMINISTRADOR_NAO_IDENTIFICADO',
                                'SID': 'S-1-5-21-1-2-3-1100'}] if pending else [],
                    'Comparacao': {'PossuiReferencia': False, 'Adicionados': [], 'Removidos': []},
                }
                report['Falhas'] = report['ColetaServidoresLocais']['Avisos']
                source.write_text(json.dumps(report), encoding='utf-8')
                result = ad_v2.publish(self.root, source)
                self.assertEqual(result['Estado'], 'GERADO_COM_PENDENCIAS' if pending else 'GERADO_NO_ESCOPO_AD')
                self.assertEqual(result['ResumoServidoresLocais']['consultados'], 1)
                self.assertEqual(result['ResumoServidoresLocais']['avisos'], int(pending))
                if pending:
                    self.assertEqual(result['FalhasColeta'][0]['SID'], 'S-1-5-21-1-2-3-1100')
                self.assertEqual(ad_v2.is_success(result['Estado'], 'ambos'), not pending)
                with ZipFile(ad_v2.output_dir(self.root) / ad_v2.OUTPUTS['docx']) as package:
                    from xml.etree import ElementTree as ET
                    text = ''.join(ET.fromstring(package.read('word/document.xml')).itertext())
                self.assertIn('Servidores Locais', text)
                self.assertIn('SRV-EXEMPLO | 192.0.2.10', text)
                self.assertIn('Usuários locais', text)

    def test_runner_can_collect_evidence_or_xlsx_separately(self):
        for output in ('evidencias', 'xlsx'):
            with self.subTest(output=output):
                self.assertTrue(self.run_fake(output=output)['success'])

    def test_evidence_only_does_not_require_user_export(self):
        source = self.collection()
        report = json.loads(source.read_text(encoding='utf-8'))
        report.pop('ExportacaoUsuarios')
        source.write_text(json.dumps(report), encoding='utf-8')
        result = ad_v2.publish(self.root, source, 'evidencias')
        self.assertEqual(result['Estado'], ad_v2.SUCCESS_BY_OUTPUT['evidencias'])
        self.assertEqual({path.name for path in ad_v2.final_documents(self.root)[0]}, {'Revisao-Acessos-AD.docx'})

    def test_success_cleanup_removes_only_capture_pngs(self):
        path = self.root / 'config/auditorias.json'
        values = json.loads(path.read_text(encoding='utf-8'))
        values['remover_prints_apos_validacao'] = True
        path.write_text(json.dumps(values), encoding='utf-8')
        self.assertTrue(self.run_fake()['success'])
        source = ad_v2.collection_source(self.root)
        self.assertTrue(source.is_file())
        self.assertFalse(list((source.parent / 'evidencias').glob('*.png')))
        self.assertEqual(len(ad_v2.final_documents(self.root)[0]), 2)

    def test_runner_does_not_publish_previous_execution(self):
        ad_v2.publish(self.root, self.collection())
        class Process:
            def wait(self, timeout):
                return 0
        execution = str(uuid4())
        result = run_access_review('completa', audit_ids=['windows'], root=self.root,
            popen_factory=lambda *a, **k: Process(), execution_id=execution)
        self.assertFalse(result['success'])
        self.assertFalse((self.root / f'dados/documentos/{execution}/manifest.json').exists())
        self.assertFalse(recovery_available(self.root, execution, 'windows'))

    def test_partial_delivers_documents_without_approval_or_cleanup(self):
        result = self.run_fake(partial=True)
        self.assertFalse(result['success'])
        self.assertEqual(result['outcome'], 'warning')
        self.assertTrue(any(p.suffix == '.png' for p in ad_v2.evidence_files(self.root)))

    def test_seven_server_warnings_persist_without_payload_error_or_document_failure(self):
        import sqlite3
        from services.access_review_v1.runner import _windows_failure_message
        from services.access_review_v1.notifications import MAX_FAILURE_MESSAGE_LENGTH
        case = self
        messages = []
        failures = [
            {'Etapa':'WINRM_SERVIDORES','Alvo':target,'Codigo':'FALHA_PSRemotingTransportException'}
            for target in ('ALCIONE','ALHENA','LOG-FJ3TZ02','NASHIRA')]
        failures += [{'Etapa':'GPO_SERVIDORES','Alvo':target,'Codigo':'FORA_DOS_VINCULOS_DA_GPO'}
                     for target in ('LOG-FJ3TZ02','NASHIRA')]
        failures.append({'Etapa':'WINRM_SERVIDORES','Alvo':'REGULUS','Codigo':'ADMINISTRADOR_NAO_IDENTIFICADO'})
        class Process:
            def wait(self, timeout):
                source = case.collection(partial=True)
                data = json.loads(source.read_text(encoding='utf-8'))
                data['Falhas'] = failures
                source.write_text(json.dumps(data), encoding='utf-8')
                ad_v2.publish(case.root, source)
                self.long_message = _windows_failure_message(case.root, 0, False)
                case.assertGreater(len(self.long_message), MAX_FAILURE_MESSAGE_LENGTH)
                return 2
        def spawn(*args, **kwargs):
            marker = Path(kwargs['env']['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE'] + '.collected')
            marker.write_text('OK', encoding='ascii')
            return Process()
        with self.assertLogs('services.access_review_v1.runner', level='WARNING') as logs:
            result = run_access_review('completa', audit_ids=['windows'], root=self.root,
                popen_factory=spawn, event=lambda *event:messages.append(event[2]))
        self.assertFalse(result['success'])
        db = sqlite3.connect(self.root / 'executions.sqlite3')
        try:
            payload = json.loads(db.execute('SELECT payload_json FROM audit_execution').fetchone()[0])
        finally:
            db.close()
        audit = payload['resumo']['auditorias'][0]
        self.assertEqual(result['outcome'], 'warning')
        self.assertEqual(payload['severidade'], 'aviso')
        self.assertEqual(audit['failure_stage'], 'collection')
        self.assertLessEqual(len(audit['erro_amigavel']), MAX_FAILURE_MESSAGE_LENGTH)
        self.assertIn('7 falha(s) de coleta', audit['erro_amigavel'])
        self.assertTrue(any('detail=AD V2:' in line for line in logs.output))
        self.assertTrue(any('coleta processada com pendências' in message for message in messages))
        self.assertFalse(any('falha posterior na montagem' in message for message in messages))
        self.assertEqual(len(ad_v2.final_documents(self.root)[0]), 2)
        self.assertTrue(any(path.suffix == '.png' for path in ad_v2.evidence_files(self.root)))

    def test_rejects_path_escape_and_bad_archive(self):
        source = self.collection()
        ad_v2.publish(self.root, source)
        pointer = ad_v2.output_dir(self.root) / ad_v2.POINTER
        data = json.loads(pointer.read_text(encoding='utf-8'))
        data['Coleta'] = '../fora/Coleta-Piloto.json'
        pointer.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(ValueError):
            ad_v2.collection_source(self.root)
        bad = self.root / 'Usuarios-AD.xlsx'
        bad.write_bytes(b'invalido')
        self.assertFalse(ad_v2.validate_document(bad)['valido'])


if __name__ == '__main__':
    unittest.main()
