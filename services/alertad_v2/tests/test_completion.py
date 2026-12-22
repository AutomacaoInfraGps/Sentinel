import unittest

from alertad_v2.completion import RecoveryCompletion


def health(*, ranges=0, pending=0, status='capturing_with_gaps', gaps=2):
    return {'status':status, 'recovery_enabled':True,
            'pending':{'recent':0,'recovery':pending},
            'coverage':{'recovering_ranges':ranges,'gaps':gaps}}


class CompletionTests(unittest.TestCase):
    def test_preserved_old_gaps_do_not_prevent_settling_after_retained_capture_finishes(self):
        completion = RecoveryCompletion(60)
        self.assertFalse(completion.observe(health(), monotonic_now=10))
        self.assertFalse(completion.observe(health(), monotonic_now=69))
        self.assertTrue(completion.observe(health(), monotonic_now=70))

    def test_new_backlog_resets_the_settling_window(self):
        completion = RecoveryCompletion(60)
        completion.observe(health(), monotonic_now=0)
        self.assertFalse(completion.observe(health(pending=1), monotonic_now=59))
        self.assertFalse(completion.observe(health(), monotonic_now=60))
        self.assertFalse(completion.observe(health(), monotonic_now=119))
        self.assertTrue(completion.observe(health(), monotonic_now=120))

    def test_failure_or_disabled_recovery_is_not_successful_completion(self):
        for status in ('source_degraded','database_busy','storage_pressure','recovering'):
            completion = RecoveryCompletion(0)
            self.assertFalse(completion.observe(health(status=status), monotonic_now=0))
        disabled = health()
        disabled['recovery_enabled'] = False
        self.assertFalse(RecoveryCompletion(0).observe(disabled, monotonic_now=0))
        self.assertFalse(RecoveryCompletion(0).observe(health(ranges=1), monotonic_now=0))

    def test_first_empty_queue_read_does_not_prove_an_empty_plan(self):
        self.assertFalse(RecoveryCompletion(0).observe({'status':'capturing','recovery_enabled':True}, monotonic_now=0))
