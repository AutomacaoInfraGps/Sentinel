from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.contracts import Envelope
from alertad_v2.integrated import IntegratedEffects
from alertad_v2.detection import EffectStore
from alertad_v2.database import ForeignDatabase
from tests.test_capture_journal import NOW
from tests.test_detection import auth, pending


class IntegratedTests(unittest.TestCase):
    def test_daily_detail_and_core_effects_commit_atomically_and_replay_once(self):
        with tempfile.TemporaryDirectory() as folder:
            with IntegratedEffects(Path(folder)/'effects.db') as store:
                rows = pending(auth('a'), auth('b'), auth('c'))
                store.apply(rows, now=NOW)
                store.apply(rows, now=NOW)
                self.assertEqual(store._one('SELECT failures FROM daily_counts')[0], 3)
                self.assertEqual(store._one('SELECT COUNT(*) FROM event_details')[0], 3)
                self.assertEqual(len(store.alerts()), 1)
                with patch.object(store, '_commit', side_effect=RuntimeError('synthetic')):
                    with self.assertRaises(RuntimeError):
                        store.apply(pending(auth('d')), now=NOW)
                self.assertEqual(store.account('service-a')['failures_total'], 3)
                self.assertEqual(store._one('SELECT failures FROM daily_counts')[0], 3)

    def test_new_integrated_store_does_not_silently_upgrade_hml_store(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'effects.db'
            with EffectStore(path):
                pass
            before = path.read_bytes()
            with self.assertRaises(ForeignDatabase):
                IntegratedEffects(path)
            self.assertEqual(path.read_bytes(), before)

    def test_brasilia_day_uses_occurrence_not_processing_date(self):
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as folder:
            with IntegratedEffects(Path(folder)/'effects.db') as store:
                # UTC midnight belongs to the previous local date.
                event = auth('one', -12*3600)
                store.apply(pending(event), now=NOW)
                self.assertEqual(store._one('SELECT day FROM daily_counts')[0], '2026-12-02')

    def test_details_keep_original_binding_after_scope_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            with IntegratedEffects(Path(folder)/'effects.db') as store:
                store.apply(pending(auth('one',account='original')), now=NOW)
                store.apply(pending(auth('one',account='original')), now=NOW)
                self.assertEqual(store._one('SELECT account_id FROM event_details')[0], 'original')

    def test_kerberos_negotiation_is_neither_failed_login_nor_success(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            with IntegratedEffects(Path(folder)/'effects.db') as store:
                body=json.loads(auth('negotiation').payload_json)
                body['status']='0x19'
                store.apply(pending(Envelope('negotiation',NOW,json.dumps(body))),now=NOW)
                row=store._one('SELECT * FROM daily_counts')
                self.assertEqual((row['successes'],row['failures'],row['negotiations']),(0,0,1))
                self.assertEqual(store.account('service-a')['failures_hour'],0)
                self.assertEqual(store.alerts(),())

    def test_late_lock_and_unlock_reconcile_daily_annotations(self):
        import json
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as folder:
            with IntegratedEffects(Path(folder)/'effects.db') as store:
                store.apply(pending(auth('attempt',-5)),now=NOW)
                def lock(key,seconds,code):
                    return Envelope(key,NOW+timedelta(seconds=seconds),json.dumps({'kind':'lockout','account_id':'service-a','account_name':'service-a','event_id':code}))
                store.apply(pending(lock('lock',-10,4740)),now=NOW)
                self.assertEqual(store._one('SELECT after_lockout FROM daily_counts')[0],1)
                store.apply(pending(lock('unlock',-7,4767)),now=NOW)
                self.assertEqual(store._one('SELECT after_lockout FROM daily_counts')[0],0)

    def test_explicit_blocked_response_does_not_invent_current_lock_state(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            with IntegratedEffects(Path(folder)/'effects.db') as store:
                body=json.loads(auth('blocked').payload_json)
                body['status']='0xc0000234'
                store.apply(pending(Envelope('blocked',NOW,json.dumps(body))),now=NOW)
                self.assertIsNone(store.account('service-a')['locked'])
                self.assertEqual(store._one('SELECT after_lockout FROM daily_counts')[0],1)
                self.assertEqual(store.alerts()[0]['kind'],'after_lockout')
