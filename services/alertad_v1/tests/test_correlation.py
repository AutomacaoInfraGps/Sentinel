"""Correlacao conservadora, sem reduzir casos ambiguos ou alterar observacoes."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from itertools import permutations
import unittest

from alertad.correlation import correlate_failures


NOW = datetime(2026,11,26,15,tzinfo=timezone.utc)


def event(key,event_id,*,ms=0,account='account-a',ip='192.0.2.10',station='ws-a',
          package='NTLM',status=None,substatus=None,outcome='failure',source='dc-a',logon='3'):
    return dict(event_key=key,event_id=event_id,account=account,ip=ip,workstation=station,
                authentication_package=package,status=status or ('0x18' if event_id==4771 else '0xc000006a'),
                substatus=substatus,outcome=outcome,source_host=source,logon_type=logon,
                occurred_at_utc=(NOW+timedelta(milliseconds=ms)).isoformat())


class CorrelationTests(unittest.TestCase):
    def test_ntlm_pair_preserves_both_events_and_auditable_evidence(self):
        records=[event('a',4625,status='0xc000006d',substatus='0xc000006a'),event('b',4776,ms=8)]
        before=deepcopy(records)
        result=correlate_failures(records)
        self.assertEqual(records,before)
        self.assertEqual(2,result['distinct_failure_events'])
        self.assertEqual(1,result['estimated_failure_attempts'])
        self.assertEqual(['a','b'],result['groups'][0]['event_keys'])
        self.assertFalse(result['guaranteed_unique_logins'])

    def test_kerberos_pair_requires_explicit_package_and_compatible_failure(self):
        result=correlate_failures([event('a',4625,package='Kerberos'),event('b',4771,ms=5)])
        self.assertEqual(1,result['paired_groups'])
        self.assertEqual(0,correlate_failures([event('a',4625),event('b',4771)])['paired_groups'])
        self.assertEqual(0,correlate_failures([event('a',4625,package='Negotiate'),event('b',4771)])['paired_groups'])

    def test_never_merges_kerberos_and_ntlm_or_repeated_same_event_id(self):
        for ids in [(4771,4776),(4776,4776),(4771,4771),(4625,4625)]:
            self.assertEqual(0,correlate_failures([event('a',ids[0]),event('b',ids[1])])['paired_groups'])

    def test_separate_accounts_origins_outcomes_and_failure_reasons(self):
        first=event('a',4625)
        for changes in [dict(account='other'),dict(ip='192.0.2.20'),dict(station='ws-b'),
                        dict(status='0xc0000234'),dict(outcome='success')]:
            self.assertEqual(0,correlate_failures([first,event('b',4776,**changes)])['paired_groups'])

    def test_dc_is_not_a_client_identity(self):
        self.assertEqual(0,correlate_failures([event('a',4625,ip=None,station=None),
            event('b',4776,ip=None,station=None)])['paired_groups'])
        self.assertEqual(0,correlate_failures([event('a',4625,ip='127.0.0.1',station=None),
            event('b',4776,ip='127.0.0.1',station=None)])['paired_groups'])

    def test_only_shared_origin_fields_without_assuming_ip_hostname_mapping(self):
        self.assertEqual(1,correlate_failures([event('a',4625,ip='::ffff:192.0.2.10'),
            event('b',4776,ip=None)])['paired_groups'])
        self.assertEqual(0,correlate_failures([event('a',4625,station=None),
            event('b',4776,ip=None)])['paired_groups'])

    def test_ambiguity_keeps_all_records_even_if_one_candidate_is_nearer(self):
        records=[event('a',4625,ms=0),event('b',4776,ms=1),event('c',4776,ms=9)]
        for sequence in permutations(records):
            result=correlate_failures(sequence)
            self.assertEqual(0,result['paired_groups'])
            self.assertEqual(3,result['estimated_failure_attempts'])
            self.assertEqual(3,result['ambiguous_events'])

    def test_uniqueness_is_mutual(self):
        result=correlate_failures([event('a',4625,ms=0),event('b',4625,ms=9),event('c',4776,ms=5)])
        self.assertEqual(0,result['paired_groups'])

    def test_late_arrival_and_replay_have_stable_groups(self):
        records=[event('a',4625),event('b',4776,ms=5),event('c',4771,ms=20)]
        expected=correlate_failures(records)['groups']
        for sequence in permutations(records):
            self.assertEqual(expected,correlate_failures(sequence)['groups'])
        result=correlate_failures(records+[records[0]])
        self.assertEqual(expected,result['groups'])
        self.assertEqual(1,result['exact_duplicates'])
        conflicting=dict(records[0],workstation='other')
        with self.assertRaises(ValueError):
            correlate_failures(records+[conflicting])

    def test_window_boundaries_and_logon_type(self):
        self.assertEqual(1,correlate_failures([event('a',4625),event('b',4776,ms=10)])['paired_groups'])
        self.assertEqual(0,correlate_failures([event('a',4625),event('b',4776,ms=10.001)])['paired_groups'])
        self.assertEqual(0,correlate_failures([event('a',4625,logon='2'),event('b',4776)])['paired_groups'])
        for invalid in [0,1001,True,0.5]:
            with self.assertRaises(ValueError):
                correlate_failures([],window_ms=invalid)

    def test_dense_bucket_cannot_create_a_pair_from_another_shared_field(self):
        records=[event('anchor',4625)]+[event(str(i),4776,station=None) for i in range(65)]
        records.append(event('station-match',4776,ip=None))
        result=correlate_failures(records)
        self.assertEqual(0,result['paired_groups'])
        self.assertGreaterEqual(result['dense_events'],66)

    def test_ticket_success_and_unknown_reason_are_not_converted_to_unique_logins(self):
        records=[event('a',4624,outcome='success'),event('b',4768,outcome='success'),
                 event('c',4625,status='0xc000006d'),event('d',4776,status='0xc000006d')]
        result=correlate_failures(records)
        self.assertEqual(2,result['distinct_failure_events'])
        self.assertEqual(0,result['paired_groups'])
