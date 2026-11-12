"""Coleta completa nao depende de logout ou do fechamento do navegador."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

SRC = Path(__file__).resolve().parents[2]/'services/access_review_v1/automation/src'
sys.path.insert(0,str(SRC))
import collection_completion as completion


class CompletionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.output = self.root/'evidence'; self.output.mkdir()
        (self.root/'runtime').mkdir()

    def fixture(self, area):
        names = {'linux':['p005_1.png','p023_1.png'],'admanager':['p003_1.png','p005_1.png'],
                 'firewalls':['p014_1.png','p005_1.png','p008_1.png','regional_001.png']}[area]
        for name in names:
            (self.output/name).write_bytes(b'\x89PNG\r\n\x1a\n'+b'x'*20_000)
        result = {'capturas':names,'logout':False}
        if area=='linux': result['evidencias']={'zabbix':names[:1],'grafana':names[1:]}
        if area=='firewalls': result.update(dispositivos_descobertos=['TESTE'],regionais=[{'dispositivo':'TESTE','evidencia':'regional_001.png'}])
        return result

    def test_all_collectors_commit_validated_evidence_before_logout(self):
        for area in completion.NAMES:
            with self.subTest(area=area):
                result = self.fixture(area)
                marker = self.root/'runtime'/f'{area}.ready'
                progress = self.root/'runtime'/f'{area}.json'
                directory = self.root/'dados/execucoes'/completion.NAMES[area]
                with patch.dict(os.environ,{completion.COMPLETE_ENV:str(marker),'SENTINEL_ACCESS_REVIEW_PROGRESS_FILE':str(progress)}):
                    completion.commit_collection(result,self.output,directory,self.root,area)
                stored = json.loads((directory/f'Resultado-Auditoria{completion.NAMES[area]}.json').read_text(encoding='utf-8'))
                self.assertTrue(stored['coleta_completa'])
                self.assertFalse(stored['logout'])
                self.assertTrue(marker.is_file())
                self.assertTrue(Path(str(progress)+'.collected').is_file())

    def test_incomplete_regional_or_missing_image_never_marks_success(self):
        result = self.fixture('firewalls')
        marker = self.root/'runtime/incomplete.ready'
        with patch.dict(os.environ,{completion.COMPLETE_ENV:str(marker)}):
            result['regionais']=[]
            with self.assertRaises(ValueError):
                completion.commit_collection(result,self.output,self.root,self.root,'firewalls')
            self.assertFalse(marker.exists())
            result = self.fixture('admanager')
            (self.output/'p005_1.png').unlink()
            with self.assertRaises(OSError):
                completion.commit_collection(result,self.output,self.root,self.root,'admanager')
            self.assertFalse(marker.exists())

    def test_logout_and_close_failure_warn_without_discarding_complete_collection(self):
        result = {'coleta_completa':True}
        with patch.object(completion,'publish_detail') as publish:
            self.assertFalse(completion.safe_logout(Mock(side_effect=RuntimeError('synthetic')),result))
            context,browser = Mock(),Mock()
            context.close.side_effect=RuntimeError('synthetic')
            completion.close_browser(context,browser,False,result)
        browser.close.assert_called_once()
        self.assertEqual(result['finalizacao'],'AVISO_ENCERRAMENTO')
        self.assertTrue(publish.called)
        completion.close_browser(Mock(),browser,True,result)
        self.assertEqual(browser.close.call_count,1)

    def test_supervisor_limits_hang_after_commit_and_does_not_collect_again(self):
        process = Mock(); process.returncode=None
        process.poll.side_effect=lambda:process.returncode
        directory = self.root/'dados/execucoes/Firewalls'
        completion.save_result({'coleta_completa':True},directory,'firewalls')
        def spawn(*args,**kwargs):
            Path(kwargs['env'][completion.COMPLETE_ENV]).write_text('OK')
            return process
        def stop(owned):
            self.assertIs(owned,process)
            process.returncode=1
        with patch.object(completion.subprocess,'Popen',side_effect=spawn) as start, \
                patch.object(completion,'_terminate_owned_tree',side_effect=stop) as terminate, \
                patch.object(completion.time,'monotonic',side_effect=[0,21]), \
                patch.object(completion.time,'sleep'),patch.object(completion,'publish_detail'):
            self.assertEqual(completion.supervise('synthetic.py',[],self.root,'firewalls'),0)
        self.assertEqual(start.call_count,1)
        terminate.assert_called_once_with(process)
        result=json.loads((directory/'Resultado-AuditoriaFirewalls.json').read_text())
        self.assertEqual(result['finalizacao'],'AVISO_ENCERRAMENTO')

    def test_failure_before_commit_is_not_turned_into_success(self):
        process=Mock(returncode=1); process.poll.return_value=1
        with patch.object(completion.subprocess,'Popen',return_value=process):
            self.assertEqual(completion.supervise('synthetic.py',[],self.root,'linux'),1)


if __name__=='__main__': unittest.main()
