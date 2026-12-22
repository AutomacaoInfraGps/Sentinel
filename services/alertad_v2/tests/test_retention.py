from datetime import timedelta
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.contracts import CaptureBatch,Cursor,Lane
from alertad_v2.detection import EventProcessor
from alertad_v2.integrated import IntegratedEffects
from alertad_v2.journal import SqliteCaptureJournal,EvidenceConflict
from tests.test_capture_journal import NOW
from tests.test_detection import auth,pending


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.journal=SqliteCaptureJournal(self.root/'capture.db')
        self.effects=IntegratedEffects(self.root/'effects.db')

    def tearDown(self):
        self.effects.close()
        self.journal.close()
        self.temp.cleanup()

    def capture(self,events):
        previous=self.journal.checkpoint('synthetic',Lane.RECENT)
        sequence=(previous.sequence if previous else 0)+len(events)
        batch=CaptureBatch('synthetic',Lane.RECENT,previous,
                           Cursor(str(sequence),'generation',sequence),tuple(events))
        self.journal.append(batch)
        return batch

    def run_retention(self,*,batch_size=2,now=NOW):
        from alertad_v2.retention import RetentionManager
        manager=RetentionManager(self.journal,self.effects,batch_size=batch_size)
        for _ in range(100):
            health=manager.step(now=now,free_bytes=1024**3,force=True)
            if health['status']=='sweep_complete':
                return health
        self.fail('retention did not finish')

    def test_keeps_pending_payload_and_boundary_then_prunes_only_processed_old_payload(self):
        from alertad_v2.retention import PRUNED_PAYLOAD
        old=auth('old',-3*86400)
        boundary=auth('boundary',-2*86400)
        waiting=auth('waiting',-4*86400)
        self.capture((old,boundary,waiting))
        self.effects.apply(pending(old,boundary),now=NOW)
        self.journal.acknowledge_processed((old.event_key,boundary.event_key))
        checkpoint=self.journal.checkpoint('synthetic',Lane.RECENT)
        health=self.run_retention()
        rows={row['event_key']:dict(row) for row in self.journal._connection.execute('SELECT * FROM capture_events')}
        self.assertEqual(rows['old']['payload_json'],PRUNED_PAYLOAD)
        self.assertEqual(rows['old']['digest'],old.digest)
        self.assertEqual(rows['boundary']['payload_json'],boundary.payload_json)
        self.assertEqual(rows['waiting']['payload_json'],waiting.payload_json)
        self.assertEqual(self.journal.checkpoint('synthetic',Lane.RECENT),checkpoint)
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT],1)
        self.assertEqual(health['raw_payloads_pruned'],1)

    def test_replay_after_cleanup_and_restart_preserves_totals_and_checkpoint_receipt(self):
        events=tuple(auth(str(i),-9*86400) for i in range(3))
        batch=self.capture(events)
        EventProcessor(self.journal,self.effects).process_once(now=NOW)
        before=self.effects.account('service-a')
        self.run_retention()
        self.journal.close()
        self.effects.close()
        self.journal=SqliteCaptureJournal(self.root/'capture.db')
        self.effects=IntegratedEffects(self.root/'effects.db')
        receipt=self.journal.append(batch)
        self.assertTrue(receipt.replayed_receipt)
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT],0)
        self.effects.apply(pending(*events),now=NOW)
        self.assertEqual(self.effects.account('service-a'),before)
        self.assertEqual(self.effects._one('SELECT failures FROM daily_counts')[0],3)

    def test_removes_old_authentication_details_preserving_alerts_lockouts_and_totals(self):
        old=auth('old',-9*86400)
        boundary=auth('boundary',-7*86400)
        recent=tuple(auth('recent'+str(i),-i) for i in range(3))
        lock=auth('lock',-9*86400,event_id=4740)
        body=json.loads(lock.payload_json)
        body['kind']='lockout'
        from alertad_v2.contracts import Envelope
        lock=Envelope(lock.event_key,lock.occurred_at,json.dumps(body))
        self.effects.apply(pending(old,boundary,lock,*recent),now=NOW)
        alerts=self.effects.alerts()
        outbox=self.effects.outbox()
        totals=[tuple(row) for row in self.effects._connection.execute('SELECT * FROM daily_counts')]
        before=self.effects.account('service-a')
        health=self.run_retention()
        keys={row[0] for row in self.effects._connection.execute('SELECT event_key FROM event_details')}
        self.assertNotIn('old',keys)
        self.assertIn('boundary',keys)
        self.assertIn('lock',keys)
        self.assertEqual(self.effects.alerts(),alerts)
        self.assertEqual(self.effects.outbox(),outbox)
        self.assertEqual([tuple(row) for row in self.effects._connection.execute('SELECT * FROM daily_counts')],totals)
        self.assertEqual(self.effects.account('service-a'),before)
        self.assertEqual(health['authentication_details_deleted'],1)

    def test_failed_transaction_does_not_advance_retention_cursor(self):
        old=auth('old',-3*86400)
        self.capture((old,))
        EventProcessor(self.journal,self.effects).process_once(now=NOW)
        from alertad_v2.retention import RetentionManager,PRUNED_PAYLOAD
        manager=RetentionManager(self.journal,self.effects)
        import sqlite3
        error=sqlite3.OperationalError('database is locked')
        error.sqlite_errorcode=sqlite3.SQLITE_BUSY
        with patch.object(self.journal,'_commit',side_effect=error):
            self.assertEqual(manager.step(now=NOW,free_bytes=1024**3,force=True)['status'],'database_busy')
        self.assertEqual(self.journal._one('SELECT payload_json FROM capture_events')[0],old.payload_json)
        manager.step(now=NOW,free_bytes=1024**3,force=True)
        self.assertEqual(self.journal._one('SELECT payload_json FROM capture_events')[0],PRUNED_PAYLOAD)

    def test_small_batches_and_second_sweep_are_idempotent(self):
        events=tuple(auth(str(i),-9*86400) for i in range(9))
        self.capture(events)
        EventProcessor(self.journal,self.effects).process_once(now=NOW)
        health=self.run_retention(batch_size=2)
        self.assertEqual(health['raw_payloads_pruned'],9)
        self.assertEqual(health['authentication_details_deleted'],9)
        second=self.run_retention(batch_size=2)
        self.assertEqual(second['raw_payloads_pruned'],0)
        self.assertEqual(second['authentication_details_deleted'],0)

    def test_preserves_windows_dedup_conflict_detection_after_pruning(self):
        event=auth('old',-3*86400)
        self.capture((event,))
        EventProcessor(self.journal,self.effects).process_once(now=NOW)
        self.run_retention()
        changed=auth('old',-3*86400,event_id=4625)
        with self.assertRaises(EvidenceConflict):
            self.capture((changed,))

    def test_low_disk_does_not_attempt_write_or_vacuum(self):
        from alertad_v2.retention import RetentionManager
        manager=RetentionManager(self.journal,self.effects)
        with patch.object(self.journal,'_transaction',side_effect=AssertionError('unexpected write')):
            self.assertEqual(manager.step(now=NOW,free_bytes=1024,force=True)['status'],'insufficient_reserve')

    def test_runtime_automatically_cleans_after_processing_without_losing_effects(self):
        from alertad_v2.retention import PRUNED_PAYLOAD
        from alertad_v2.runtime import Runtime
        from alertad_v2.recovery import RecoveryController
        from alertad_v2.simulated import SimulatedLog
        self.capture((auth('old',-9*86400),))
        runtime=Runtime(RecoveryController(self.journal,SimulatedLog(),source_name='runtime'),
                        self.effects,self.root/'health.json',free_bytes=lambda:1024**3,clock=lambda:NOW)
        runtime.start(now=NOW)
        health=runtime.step(now=NOW)
        self.assertEqual(health['retention']['raw_payloads_pruned'],1)
        self.assertEqual(health['retention']['authentication_details_deleted'],1)
        self.assertEqual(self.journal._one('SELECT payload_json FROM capture_events')[0],PRUNED_PAYLOAD)
        self.assertEqual(self.effects.account('service-a')['failures_total'],1)

    def test_monthly_graph_and_ranking_survive_authentication_detail_cleanup(self):
        from alertad_v2.web_projection import build_projection
        from alertad_v2.windows_source import Scope
        sid='S-1-5-21-1-2-3-10'
        scope=Scope({sid:'service-a'},domains=('example.test',))
        self.effects.apply(pending(*(auth(str(i),account=sid) for i in range(3))),now=NOW)
        reference=NOW+timedelta(days=12)
        self.effects.tick(now=reference)
        before=build_projection(self.root,scope,now=reference)
        self.assertEqual(before['monthly_summary']['account_ranking']['accounts'][0]['total'],1)
        self.run_retention(now=reference)
        after=build_projection(self.root,scope,now=reference)
        self.assertEqual(self.effects._one('SELECT COUNT(*) FROM event_details')[0],0)
        self.assertEqual(after['monthly_summary'],before['monthly_summary'])
        self.assertEqual(after['accounts'],before['accounts'])

    def cli(self):
        import importlib.util
        path=Path(__file__).resolve().parents[1]/'scripts/maintain_retention.py'
        spec=importlib.util.spec_from_file_location('retention_cli_test',path)
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_offline_inspection_is_readonly_and_apply_refuses_running_owner(self):
        import io
        from contextlib import redirect_stdout
        from alertad_v2.instance import instance_lock
        module=self.cli()
        before={name:(self.root/name).read_bytes() for name in ('capture.db','effects.db')}
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(module.main(['--state-dir',str(self.root)]),0)
        self.assertFalse(json.loads(output.getvalue())['database_changed'])
        with instance_lock(self.root/'instance.lock'),redirect_stdout(io.StringIO()):
            self.assertEqual(module.main(['--state-dir',str(self.root),'--apply']),1)
        self.assertEqual(before,{name:(self.root/name).read_bytes() for name in before})

    def test_offline_apply_reuses_existing_databases_without_starting_worker(self):
        import io
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        from alertad_v2.retention import PRUNED_PAYLOAD
        event=auth('old',-9*86400)
        self.capture((event,))
        EventProcessor(self.journal,self.effects).process_once(now=NOW)
        module=self.cli()
        with patch.object(module,'datetime',SimpleNamespace(now=lambda tz:NOW)),redirect_stdout(io.StringIO()) as output:
            self.assertEqual(module.main(['--state-dir',str(self.root),'--apply']),0)
        report=json.loads(output.getvalue())
        self.assertEqual(report['status'],'OK')
        self.assertFalse(report['worker_started'])
        self.assertFalse(report['physical_compaction'])
        self.assertEqual(self.journal._one('SELECT payload_json FROM capture_events')[0],PRUNED_PAYLOAD)
        self.assertEqual(self.effects._one('SELECT COUNT(*) FROM event_details')[0],0)

    def test_offline_apply_rejects_foreign_database_without_creating_locks(self):
        import io
        import sqlite3
        from contextlib import closing,redirect_stdout
        foreign=self.root/'foreign'
        foreign.mkdir()
        with closing(sqlite3.connect(foreign/'capture.db')) as connection:
            connection.execute('CREATE TABLE sample(value)')
        (foreign/'effects.db').write_bytes((self.root/'effects.db').read_bytes())
        before={path.name:path.read_bytes() for path in foreign.iterdir()}
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.cli().main(['--state-dir',str(foreign),'--apply']),1)
        self.assertEqual(before,{path.name:path.read_bytes() for path in foreign.iterdir()})
