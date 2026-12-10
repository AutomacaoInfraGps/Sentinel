from concurrent.futures import Future
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from services.access_review_v1.session_gate import SessionGate, desktop_lease
from services.access_review_v1.windows_sessions import Session, SessionError, NOTICE, WindowsSessions
from services.access_review_v1.outcomes import classify, exit_code


class GateTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.a = Session(4, 'DOMAIN\\alice', 0, 2, 101)
        self.b = Session(5, 'DOMAIN\\bob', 0, 2, 102)
        self.provider = Mock()
        self.provider.sessions.return_value = [self.a, self.b]
        self.gate = SessionGate(self.provider, 'DOMAIN\\service', clock=lambda: self.now)
        self.gate.pool.shutdown()
        self.gate.pool = Mock()
        self.futures = []
        def submit(*args):
            future = Future()
            self.futures.append(future)
            return future
        self.gate.pool.submit.side_effect = submit
        self.addCleanup(self.gate.close)

    def test_only_yes_disconnects_after_180_seconds_once(self):
        self.assertEqual(self.gate.step(), 'SESSION_WAITING')
        self.futures[0].set_result(True)
        self.futures[1].set_result(False)
        self.assertEqual(self.gate.step(), 'SESSION_DISCONNECT_PENDING')
        self.now = 179
        self.gate.step()
        self.provider.disconnect.assert_not_called()
        self.now = 180
        self.gate.step()
        self.provider.disconnect.assert_called_once_with(self.a)
        self.assertEqual(self.gate.pool.submit.call_count, 2)

    def test_no_and_timeout_do_not_disconnect_or_repeat_notice(self):
        self.gate.step()
        for future in self.futures:
            future.set_result(False)
        self.now = 1000
        for _ in range(3):
            self.assertEqual(self.gate.step(), 'SESSION_WAITING')
        self.provider.disconnect.assert_not_called()
        self.assertEqual(self.gate.pool.submit.call_count, 2)

    def test_freed_slot_cancels_other_consents_and_disconnected_sessions_do_not_count(self):
        self.gate.step()
        self.futures[0].set_result(True)
        self.gate.step()
        self.provider.sessions.return_value = [self.a, Session(5, self.b.account, 4, 2, 102)]
        self.now = 999
        self.assertEqual(self.gate.step(), 'SESSION_READY')
        self.provider.disconnect.assert_not_called()

    def test_reused_id_never_inherits_consent(self):
        self.gate.step()
        self.futures[0].set_result(True)
        self.gate.step()
        self.provider.sessions.return_value = [Session(4, self.a.account, 0, 2, 999), self.b]
        self.now = 181
        self.gate.step()
        self.provider.disconnect.assert_not_called()

    def test_own_active_session_waits_but_disconnected_can_be_reused(self):
        self.provider.sessions.return_value = [Session(7, 'DOMAIN\\service', 0, 2, 1)]
        self.assertEqual(self.gate.step(), 'SERVICE_SESSION_ACTIVE')
        self.provider.sessions.return_value = [Session(7, 'DOMAIN\\service', 4, 2, 1)]
        self.assertEqual(self.gate.step(), 'SESSION_READY')
        self.gate.reuse = False
        self.assertEqual(self.gate.step(), 'SESSION_REUSE_CONFLICT')
        self.provider.disconnect.assert_not_called()

    def test_failed_inventory_is_not_available(self):
        self.provider.sessions.side_effect = SessionError('SESSION_QUERY_FAILED', 5)
        with self.assertRaises(SessionError):
            self.gate.step()
        self.gate.pool.submit.assert_not_called()

    def test_desktop_is_exclusive_and_released(self):
        with tempfile.TemporaryDirectory() as root:
            with desktop_lease(root):
                with self.assertRaises(SessionError) as caught:
                    with desktop_lease(root):
                        self.fail('Lock duplicado')
                self.assertEqual(caught.exception.code, 'DESKTOP_BUSY')
            with desktop_lease(root):
                pass

    def test_warning_requires_valid_partial_documents_and_does_not_approve(self):
        self.assertEqual(classify([{'status': 'FALHA', 'partial_documents_valid': True}]), 'warning')
        self.assertEqual(classify([{'status': 'FALHA', 'partial_documents_valid': False}]), 'failed')
        self.assertEqual(classify([]), 'failed')
        self.assertEqual(exit_code({'success': False, 'outcome': 'warning'}), 2)
        self.assertEqual(exit_code({'success': False}), 1)
        self.assertEqual(exit_code({'success': True}), 0)
        self.assertEqual(exit_code({'success': False, 'code': 'DESKTOP_BUSY'}), 3)

    def test_notice_has_no_guarantee_or_account_inventory(self):
        self.assertNotIn('não serão perdidos', NOTICE)
        self.assertNotIn('alice', NOTICE)

    def test_prompt_uses_the_authenticated_requester(self):
        self.gate.requester = 'DOMAIN\\solicitante'
        self.gate.step()
        self.gate.pool.submit.assert_any_call(self.provider.ask, self.a, 'DOMAIN\\solicitante')

    def test_native_prompt_uses_yes_no_default_no_90_seconds_and_requester(self):
        provider = WindowsSessions.__new__(WindowsSessions)
        provider.api = Mock()
        provider.sessions = Mock(return_value=[self.a])
        for response in (6, 7, 32000):
            def send(*args):
                self.assertIn('Solicitado por: pessoa', args[4])
                self.assertNotIn('DOMAIN\\alice', args[4])
                self.assertEqual(args[6:8], (0x124, 90))
                args[8]._obj.value = response
                return True
            provider.api.WTSSendMessageW.side_effect = send
            self.assertEqual(provider.native_question(self.a, 'pessoa'), response)

    def test_native_prompt_revalidates_logon_before_sending(self):
        provider = WindowsSessions.__new__(WindowsSessions)
        provider.api = Mock()
        provider.sessions = Mock(return_value=[Session(self.a.id, self.a.account, 0, 2, 999)])
        with self.assertRaises(SessionError):
            provider.native_question(self.a, 'pessoa')
        provider.api.WTSSendMessageW.assert_not_called()

    def test_missing_native_response_is_a_denial_but_permission_errors_remain_errors(self):
        provider = WindowsSessions.__new__(WindowsSessions)
        provider.ask_result = Mock(side_effect=SessionError('SESSION_NOTICE_TIMEOUT'))
        with self.assertLogs('services.access_review_v1.windows_sessions', level='WARNING'):
            self.assertFalse(provider.ask(self.a, 'pessoa'))
        provider.ask_result.side_effect = SessionError('SESSION_NOTICE_FAILED', 5)
        with self.assertRaises(SessionError) as caught:
            provider.ask(self.a, 'pessoa')
        self.assertEqual(caught.exception.winerror, 5)


if __name__ == '__main__':
    unittest.main()
