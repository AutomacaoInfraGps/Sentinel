import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from PIL import Image
from services.access_review_v1 import integrated_test
from services.access_review_v1.persistence import JobStore
from services.access_review_v1.windows_sessions import Session


class IntegratedTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)

    def test_busy_probe_uses_real_claim_without_creating_a_second_job(self):
        data = self.root / 'instance/access_review'
        store = JobStore(data)
        identifier = str(uuid4())
        store.claim({'id': identifier, 'kind': 'revisao_acessos', 'status': 'running', 'created_at': time.time(), 'meta': {}})
        self.assertEqual(integrated_test.check_busy(data), 0)
        with store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0], 1)
        report = json.loads((self.root / 'resultados-teste' / ('integrado-' + identifier) / 'Concorrencia.json').read_text())
        self.assertEqual(report['code'], 'REVIEW_BUSY')

    def test_without_active_collection_probe_does_not_add_any_job(self):
        data = self.root / 'instance/access_review'
        self.assertEqual(integrated_test.check_busy(data), 1)
        with JobStore(data).connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0], 0)

    def test_snapshot_does_not_include_account_inventory(self):
        provider = Mock()
        provider.sessions.return_value = [Session(17, 'DOMAIN\\svc', 4, 2, 123), Session(6, 'DOMAIN\\other', 0, 2, 1)]
        result = integrated_test.own_sessions(provider, 'DOMAIN\\svc')
        self.assertEqual(result, [{'id': 17, 'state': 4, 'logon': 123}])
        self.assertNotIn('DOMAIN', json.dumps(result))

    def test_harness_reserves_dispatches_once_and_writes_consolidated_report(self):
        data = self.root / 'instance/access_review'
        data.mkdir(parents=True)
        provider = Mock()
        provider.sessions.return_value = [Session(17, 'DOMAIN\\svc', 4, 2, 123)]
        def dispatch(identifier, root, progress, cancelled, **kwargs):
            self.assertFalse(kwargs['request_consent'])
            store = JobStore(root)
            current = store.get(identifier)
            current['meta']['_automate'] = {'state': 'executing', 'session_id': 17}
            store.save(current)
            kwargs['observe'](current)
            result = {'success': False, 'outcome': 'warning', 'message': 'Documentos com pendências.'}
            current.update(status='completed', result=result)
            store.save(current)
            kwargs['observe'](current)
            return result
        with patch.object(integrated_test, 'prepare', return_value=data), \
             patch.object(integrated_test, 'configuration'), \
             patch.object(integrated_test, 'WindowsSessions', return_value=provider), \
             patch.object(integrated_test, 'dispatch', side_effect=dispatch) as trigger, \
             patch.object(integrated_test, 'artifacts', return_value={'both_documents_present': True, 'captures_present': True,
                          'footer_author_sentinel': True, 'footer_collection_time': True}), \
             patch.dict('os.environ', {}):
            self.assertEqual(integrated_test.run(self.root, 'DOMAIN\\svc'), 2)
        trigger.assert_called_once()
        report = json.loads(next((self.root / 'resultados-teste').glob('*/Resultado-Integrado.json')).read_text(encoding='utf-8'))
        self.assertTrue(report['same_session_observed'])
        self.assertTrue(report['technical_checks_passed'])
        self.assertTrue(report['concurrency']['blocked'])

    def test_artifact_verification_rejects_changed_capture(self):
        data = self.root / 'instance/access_review'
        source = data / 'dados/execucoes/ServidoresWindows/AD-V2/test/Coleta-Piloto.json'
        source.parent.mkdir(parents=True)
        image = source.parent / 'evidencias/a.png'
        image.parent.mkdir()
        Image.new('RGB', (4, 4)).save(image)
        source.write_text(json.dumps({'Controles': [{'Capturas': [{'Arquivo': 'a.png', 'SHA256': '0' * 64}]}]}))
        with patch.object(integrated_test.ad_v2, 'final_documents', return_value=([], {})), \
             patch.object(integrated_test.ad_v2, 'collection_source', return_value=source), self.assertRaises(ValueError):
            integrated_test.artifacts(data, str(uuid4()), 0)

    def test_valid_artifacts_include_footer_and_collection_time_checks(self):
        from zipfile import ZipFile
        data = self.root / 'instance/access_review'
        identifier = str(uuid4())
        source = data / 'dados/execucoes/ServidoresWindows/AD-V2/test/Coleta-Piloto.json'
        source.parent.mkdir(parents=True)
        image = source.parent / 'evidencias/a.png'
        image.parent.mkdir()
        Image.new('RGB', (4, 4)).save(image)
        timestamp = '2026-12-09T09:46:30-03:00'
        source.write_text(json.dumps({'Execucao': {'Inicio': timestamp}, 'Controles': [{'Capturas': [
            {'Arquivo': 'a.png', 'SHA256': hashlib.sha256(image.read_bytes()).hexdigest()}]}]}))
        docx = source.parent / 'Revisao-Acessos-AD.docx'
        expected = integrated_test.ad_v2.generator().date_text(timestamp)
        with ZipFile(docx, 'w') as package:
            package.writestr('word/footer1.xml', '<footer><text>Gerado por Sentinel - ' + expected + '</text></footer>')
        xlsx = source.parent / 'Usuarios-AD.xlsx'
        xlsx.write_bytes(b'synthetic-workbook')
        from services.access_review_v1.documents import approve_documents
        approve_documents(data,'windows',[docx,xlsx],identifier)
        with patch.object(integrated_test.ad_v2, 'final_documents', return_value=([docx, xlsx], {})), \
             patch.object(integrated_test.ad_v2, 'collection_source', return_value=source):
            result = integrated_test.artifacts(data, identifier, 0)
        self.assertEqual(result['pngs_checked'], 1)
        self.assertTrue(result['footer_collection_time'])
        self.assertTrue(result['footer_author_sentinel'])


if __name__ == '__main__':
    unittest.main()
