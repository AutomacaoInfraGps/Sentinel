from datetime import timedelta
import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from alertad_v2.directory_reader import PowerShellDirectoryReader
from alertad_v2.directory_tasks import DirectoryUnavailable
from tests.test_capture_journal import NOW


SID = 'S-1-5-21-1-2-3-10'


class DirectoryReaderTests(unittest.TestCase):
    def runner(self, **changes):
        result = {'status':'OK', 'expires_at':(NOW+timedelta(days=90)).isoformat(),
                  'last_set':NOW.isoformat(), 'never_expires':False, 'must_change':False, 'locked':False}
        result.update(changes)
        return Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(result)))

    def test_reads_supplied_computed_expiry_without_guessing_ninety_days(self):
        runner = self.runner(expires_at=(NOW+timedelta(days=12)).isoformat())
        facts = PowerShellDirectoryReader(runner=runner).read_snapshot(SID)
        self.assertEqual(facts.password.expires_at, NOW+timedelta(days=12))
        kwargs = runner.call_args.kwargs
        self.assertEqual(kwargs['env']['ALERTAD_V2_QUERY_SID'], SID)
        self.assertEqual(kwargs['timeout'], 15)
        self.assertNotIn(SID, str(runner.call_args.args[0]))

    def test_invalid_sid_never_starts_subprocess(self):
        runner = self.runner()
        with self.assertRaises(ValueError):
            PowerShellDirectoryReader(runner=runner).read_snapshot('name;command')
        self.assertEqual(runner.call_count, 0)

    def test_timeout_is_sanitized(self):
        runner = Mock(side_effect=subprocess.TimeoutExpired('private command', 15))
        with self.assertRaises(DirectoryUnavailable) as result:
            PowerShellDirectoryReader(runner=runner).read_snapshot(SID)
        self.assertNotIn('private command', str(result.exception))

    def test_invalid_boolean_and_missing_policy_are_unavailable(self):
        for changes in ({'locked':'false'}, {'expires_at':None}, {'never_expires':1}):
            with self.subTest(changes=changes), self.assertRaises(DirectoryUnavailable):
                PowerShellDirectoryReader(runner=self.runner(**changes)).read_snapshot(SID)

    def test_unavailable_and_non_json_responses_do_not_expose_native_output(self):
        for payload in ('private native output', '{"status":"unavailable"}'):
            runner = Mock(return_value=SimpleNamespace(returncode=0, stdout=payload))
            with self.assertRaises(DirectoryUnavailable) as result:
                PowerShellDirectoryReader(runner=runner).read_snapshot(SID)
            self.assertNotIn('private native output', str(result.exception))
