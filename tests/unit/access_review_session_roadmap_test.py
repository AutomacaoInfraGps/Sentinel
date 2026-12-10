from concurrent.futures import Future
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from services.access_review_v1.session_test import participants, refusal_phase, ConsentingParticipants, consent_phase, run
from services.access_review_v1.windows_sessions import Session, SessionError


class SessionRoadmapTest(unittest.TestCase):
    def setUp(self):
        self.a = Session(2, 'DOMAIN\\alice', 0, 2, 100)
        self.b = Session(6, 'DOMAIN\\bob', 0, 2, 200)
        self.provider = Mock()
        self.provider.sessions.return_value = [self.a, self.b, Session(17, 'DOMAIN\\svc', 4, 2, 300)]
        self.clock = 0

    def test_only_explicit_participants_can_be_targeted(self):
        accounts = ['DOMAIN\\alice', 'DOMAIN\\bob']
        self.assertEqual(participants(self.provider, accounts, 'DOMAIN\\svc'), [self.a, self.b])
        for invalid in (['DOMAIN\\other', 'DOMAIN\\bob'], accounts[:1], [accounts[0]] * 2):
            with self.assertRaises(SessionError):
                participants(self.provider, invalid, 'DOMAIN\\svc')
        with self.assertRaises(SessionError):
            participants(self.provider, accounts, 'DOMAIN\\alice')
        self.provider.ask_result.assert_not_called()
        self.provider.disconnect.assert_not_called()

    def test_no_and_timeout_phase_can_never_disconnect_even_if_yes_was_clicked(self):
        class ImmediatePool:
            def __init__(self, **kwargs):
                pass
            def submit(self, fn, *args):
                future = Future()
                future.set_result(fn(*args))
                return future
            def shutdown(self, **kwargs):
                pass
        self.provider.ask_result.side_effect = [7, 32000, 6, 32000, 32000, 7]
        with patch('services.access_review_v1.session_test.ThreadPoolExecutor', ImmediatePool):
            result = refusal_phase(self.provider, [self.a, self.b], 'requester', clock=Mock(side_effect=[0, 90, 90]))
            self.assertTrue(result['no_received'])
            self.assertTrue(result['timeout_received'])
            self.assertTrue(result['sessions_unchanged'])
            result = refusal_phase(self.provider, [self.a, self.b], 'requester', clock=Mock(side_effect=[0, 90, 90]))
            self.assertFalse(result['no_received'])
            result = refusal_phase(self.provider, [self.a, self.b], 'requester', clock=Mock(side_effect=[0, 90, 90]))
            self.assertTrue(result['no_received'])
            self.assertTrue(result['timeout_received'])
        self.provider.disconnect.assert_not_called()

    def test_refusal_keeps_partial_diagnostics_and_fails_fast_on_access_denied(self):
        class ImmediatePool:
            def __init__(self, **kwargs):
                pass
            def submit(self, fn, *args):
                future = Future()
                try:
                    future.set_result(fn(*args))
                except Exception as exc:
                    future.set_exception(exc)
                return future
            def shutdown(self, **kwargs):
                pass
        self.provider.ask_result.side_effect = [7, SessionError('SESSION_NOTICE_FAILED', 5)]
        evidence = {}
        with patch('services.access_review_v1.session_test.ThreadPoolExecutor', ImmediatePool), self.assertRaises(SessionError):
            refusal_phase(self.provider, [self.a, self.b], 'requester', evidence=evidence)
        self.assertEqual(evidence['deliveries'][0]['response'], 7)
        self.assertEqual(evidence['deliveries'][1]['winerror'], 5)
        self.assertEqual(evidence['deliveries'][1]['session_id'], 6)
        self.provider.disconnect.assert_not_called()

    def test_enforced_expiry_is_recorded_separately_from_native_timeout(self):
        class ImmediatePool:
            def __init__(self, **kwargs):
                pass
            def submit(self, fn, *args):
                future = Future()
                try:
                    future.set_result(fn(*args))
                except Exception as exc:
                    future.set_exception(exc)
                return future
            def shutdown(self, **kwargs):
                pass
        error = SessionError('SESSION_NOTICE_TIMEOUT')
        error.response_window_elapsed = True
        error.diagnostics = [{'event': 'NATIVE_STARTED', 'session_id': self.a.id}]
        self.provider.ask_result.side_effect = [error, 7]
        with patch('services.access_review_v1.session_test.ThreadPoolExecutor', ImmediatePool):
            result = refusal_phase(self.provider, [self.a, self.b], 'requester', clock=Mock(side_effect=[0, 98, 98]))
        self.assertTrue(result['no_received'])
        self.assertTrue(result['no_response_expired'])
        self.assertTrue(result['native_api_stalled'])
        self.assertFalse(result['native_timeout_confirmed'])
        self.assertFalse(result['timeout_received'])
        self.assertEqual(result['deliveries'][0]['status'], 'EXPIRED_BY_EXECUTOR')
        self.assertFalse(result['deliveries'][0]['authorization'])
        self.provider.disconnect.assert_not_called()

    def test_whitelist_delay_and_yes_are_enforced_besides_gate(self):
        proxy = ConsentingParticipants(self.provider, [self.a, self.b], lambda: self.clock, disconnect_account=self.a.account)
        with self.assertRaises(ValueError):
            proxy.disconnect(self.a)
        self.provider.ask_result.return_value = 7
        self.assertFalse(proxy.ask(self.a, 'requester'))
        self.clock = 200
        with self.assertRaises(ValueError):
            proxy.disconnect(self.a)
        self.provider.ask_result.return_value = 6
        self.assertTrue(proxy.ask(self.a, 'requester'))
        self.clock = 379
        with self.assertRaises(ValueError):
            proxy.disconnect(self.a)
        self.clock = 380
        self.provider.disconnect.return_value = True
        self.assertTrue(proxy.disconnect(self.a))
        with self.assertRaises(ValueError):
            proxy.disconnect(self.b)
        self.provider.disconnect.assert_called_once_with(self.a)

    def test_unexpected_active_identity_aborts_before_new_messages(self):
        proxy = ConsentingParticipants(self.provider, [self.a, self.b], disconnect_account=self.a.account)
        self.provider.sessions.return_value = [self.a, Session(6, 'DOMAIN\\other', 0, 2, 999)]
        with self.assertRaises(ValueError):
            proxy.sessions()
        self.provider.ask_result.assert_not_called()
        self.provider.disconnect.assert_not_called()

    def test_two_yes_release_only_one_slot_with_actual_gate(self):
        self.provider.ask_result.return_value = 6
        def disconnect(target):
            self.provider.sessions.return_value = [Session(s.id, s.account, 4 if s.id == target.id else s.state, s.protocol, s.logon)
                                                   for s in self.provider.sessions.return_value]
            return True
        self.provider.disconnect.side_effect = disconnect
        def sleep(seconds):
            import time
            self.clock += seconds
            time.sleep(0.001)  # Permite que as duas perguntas simuladas terminem.
        result = consent_phase(self.provider, [self.a, self.b], 'DOMAIN\\svc', 'requester',
                               disconnect_account=self.a.account, clock=lambda: self.clock, sleep=sleep)
        self.assertTrue(result['both_accepted'])
        self.assertTrue(result['one_disconnect_only'])
        self.assertTrue(result['minimum_delay_respected'])
        self.assertTrue(result['slot_released'])
        self.assertTrue(result['original_sessions_still_exist'])
        self.provider.disconnect.assert_called_once_with(self.a)
        self.assertEqual(result['target_session_id'], self.a.id)
        self.assertTrue(result['only_selected_target_disconnected'])

    def test_observer_yes_never_authorizes_disconnecting_observer(self):
        proxy = ConsentingParticipants(self.provider, [self.a, self.b], lambda: self.clock, disconnect_account=self.a.account)
        self.provider.ask_result.return_value = 6
        self.assertFalse(proxy.ask(self.b, 'requester'))
        message = self.provider.ask_result.call_args.args[2]
        self.assertIn('SUA conexão NÃO será desconectada', message)
        self.clock = 500
        with self.assertRaises(ValueError):
            proxy.disconnect(self.b)
        self.provider.disconnect.assert_not_called()

    def test_missing_or_unknown_disconnect_target_never_sends_notices(self):
        for account in ('', 'DOMAIN\\other'):
            with self.assertRaises(SessionError):
                ConsentingParticipants(self.provider, [self.a, self.b], disconnect_account=account)
        self.provider.ask_result.assert_not_called()

    def test_stage_two_only_does_not_repeat_refusal_or_claim_it_passed(self):
        final = {key: True for key in ('both_accepted', 'one_disconnect_only', 'minimum_delay_respected',
                                     'slot_released', 'original_sessions_still_exist', 'only_selected_target_disconnected')}
        with tempfile.TemporaryDirectory() as folder, \
             patch('services.access_review_v1.session_test.WindowsSessions', return_value=self.provider), \
             patch('services.access_review_v1.session_test.refusal_phase') as refusal, \
             patch('services.access_review_v1.session_test.consent_phase', return_value=final) as consent:
            root = Path(folder)
            self.assertEqual(run(root, [self.a.account, self.b.account], 'DOMAIN\\svc',
                                 phase='consent', disconnect_account=self.a.account), 0)
            report = json.loads(next((root / 'resultados-teste').glob('*/Resultado-Sessoes.json')).read_text(encoding='utf-8'))
        refusal.assert_not_called()
        self.assertEqual(consent.call_args.kwargs['disconnect_account'], self.a.account)
        self.assertEqual(report['refusal']['status'], 'NOT_RUN')
        self.assertEqual(report['disconnect_target_id'], self.a.id)


if __name__ == '__main__':
    unittest.main()
