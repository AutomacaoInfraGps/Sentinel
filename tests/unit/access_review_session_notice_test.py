import json
import subprocess
import unittest
from unittest.mock import Mock
from services.access_review_v1.session_notice import bounded_question
from services.access_review_v1.windows_sessions import Session, SessionError


class BoundedNoticeTest(unittest.TestCase):
    def setUp(self):
        self.session = Session(6, 'DOMAIN\\participant', 0, 2, 200)
        self.process = Mock(returncode=0)
        self.process.poll.return_value = 0
        self.process.communicate.return_value = ('{"event":"NATIVE_RETURNED","session_id":6,"response":7}\n', None)
        self.factory = Mock(return_value=self.process)
        self.guard = Mock()
        self.guard_factory = Mock(return_value=self.guard)

    def ask(self):
        return bounded_question(self.session, 'requester', popen_factory=self.factory, guard_factory=self.guard_factory)

    def test_bounded_worker_uses_stdin_and_returns_native_response(self):
        self.assertEqual(self.ask(), 7)
        command = self.factory.call_args.args[0]
        self.assertNotIn('DOMAIN\\participant', repr(command))
        self.assertNotIn('requester', repr(command))
        self.assertEqual(json.loads(self.process.communicate.call_args.args[0])['session']['id'], 6)
        self.assertEqual(self.process.communicate.call_args.kwargs['timeout'], 98)
        self.guard.close.assert_called_once()

    def test_access_denied_has_native_code_and_per_session_diagnostics(self):
        self.process.returncode = 1
        self.process.communicate.return_value = ('{"event":"NATIVE_STARTED","session_id":6}\n'
            '{"event":"FAILED","session_id":6,"code":"SESSION_NOTICE_FAILED","winerror":5}\n', None)
        with self.assertRaises(SessionError) as caught:
            self.ask()
        self.assertEqual(caught.exception.code, 'SESSION_NOTICE_FAILED')
        self.assertEqual(caught.exception.winerror, 5)
        self.assertEqual(caught.exception.diagnostics[-1]['session_id'], 6)

    def test_stalled_call_kills_only_its_own_child_and_is_not_a_user_timeout(self):
        trace = '{"event":"NATIVE_STARTED","session_id":6}\n'
        self.process.communicate.side_effect = [subprocess.TimeoutExpired('owned-child', 98, output=trace), (trace, None)]
        with self.assertRaises(SessionError) as caught:
            self.ask()
        self.assertEqual(caught.exception.code, 'SESSION_NOTICE_TIMEOUT')
        self.process.kill.assert_called_once()
        self.guard.close.assert_called_once()
        self.assertEqual(caught.exception.diagnostics[-1]['event'], 'NATIVE_STARTED')

    def test_yes_after_response_deadline_is_never_accepted(self):
        self.process.communicate.return_value = ('{"event":"NATIVE_STARTED","session_id":6,"at_monotonic":10}\n'
            '{"event":"NATIVE_RETURNED","session_id":6,"response":6,"at_monotonic":101}\n', None)
        with self.assertRaises(SessionError) as caught:
            self.ask()
        self.assertEqual(caught.exception.code, 'SESSION_NOTICE_TIMEOUT')
        self.assertTrue(caught.exception.response_window_elapsed)


if __name__ == '__main__':
    unittest.main()
