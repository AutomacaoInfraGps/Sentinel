import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from services.access_review_v1 import diagnose_session as diagnostic


class SessionDiagnosticTest(unittest.TestCase):
    def test_desktop_lock_is_failure_and_mouse_is_opt_in(self):
        with tempfile.TemporaryDirectory() as temporary:
            for move in (False, True):
                folder = Path(temporary) / str(move)
                probe = Mock()
                probe.available.return_value = False
                probe.idle_seconds.return_value = 80
                with patch.object(diagnostic, 'DesktopProbe', return_value=probe), \
                     patch.object(diagnostic.time, 'monotonic', side_effect=[0,0,70]), \
                     patch.object(diagnostic.time, 'sleep'), \
                     patch('PIL.ImageGrab.grab') as grab:
                    arguments = ['--skip-vault','--seconds','70','--output',str(folder)] + (['--move-mouse'] if move else [])
                    self.assertEqual(diagnostic.main(arguments), 2)
                result = json.loads((folder / 'Resultado.json').read_text(encoding='utf-8'))
                self.assertFalse(result['success'])
                self.assertTrue(all(sample['code'] == 'DESKTOP_UNAVAILABLE' for sample in result['samples']))
                probe.move.assert_not_called()
                grab.assert_not_called()

    def test_vault_failure_is_coded_without_secret_and_does_not_count_admin_as_required(self):
        from services.access_review_v1.service_account import ServiceAccountError
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'report'
            probe = Mock()
            probe.available.return_value = True
            probe.idle_seconds.return_value = 75
            with patch.object(diagnostic, 'DesktopProbe', return_value=probe), \
                 patch.object(diagnostic.time, 'monotonic', side_effect=[0,0,70]), \
                 patch.object(diagnostic.time, 'sleep'), patch('PIL.ImageGrab.grab'), \
                 patch('services.access_review_v1.service_account.service_credentials', side_effect=ServiceAccountError('SECRET_NEVER_DISPLAY', 'VAULT_UNAVAILABLE')):
                self.assertEqual(diagnostic.main(['--seconds','70','--output',str(folder)]), 2)
            raw = (folder / 'Resultado.json').read_text(encoding='utf-8')
            self.assertNotIn('SECRET_NEVER_DISPLAY', raw)
            self.assertTrue(any(check['code'] == 'VAULT_UNAVAILABLE' and not check['success'] for check in json.loads(raw)['checks']))
            probe.move.assert_not_called()

    def test_service_probe_closes_only_its_test_process(self):
        with tempfile.TemporaryDirectory() as temporary:
            process = Mock()
            process.wait.return_value = 1
            process.poll.return_value = 1
            args = Mock(seconds=70, move_mouse=False)
            result = {'checks':[]}
            with patch('services.access_review_v1.service_account.service_credentials', return_value=('TEST\\technical','SECRET_NEVER_DISPLAY')), \
                 patch('services.access_review_v1.service_account.WindowsLogonProcess', return_value=process), \
                 patch('services.access_review_v1.process_guard.ProcessGuard') as guard:
                self.assertEqual(diagnostic.service_probe(args, Path(temporary), result), 2)
            process.resume.assert_called_once()
            process.close.assert_called_once()
            process.kill.assert_not_called()
            guard.return_value.close.assert_called_once()
            self.assertNotIn('SECRET_NEVER_DISPLAY', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
