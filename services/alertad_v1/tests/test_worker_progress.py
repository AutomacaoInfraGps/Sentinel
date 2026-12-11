"""Progress reporting with simulated time and synthetic events only."""
import tempfile
import unittest
from unittest.mock import patch

from tests.test_worker import FakeSource, xml_event
from tests import test_worker_database_busy as busy_helpers
from tests.test_authentication import SID, xml as authentication_xml


class WorkerProgressTests(unittest.TestCase):
    def test_long_ingestion_reports_before_cycle_ends_without_extra_checkpoint_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            elapsed = [0.0]
            with patch('alertad.worker.time.monotonic', side_effect=lambda: elapsed[0]):
                worker, store = busy_helpers.DatabaseBusyTests().make_worker(
                    folder, source=FakeSource([xml_event(i) for i in range(1, 5)]),
                    output=lambda message: elapsed.__setitem__(0, elapsed[0] + 31),
                )
                worker.batch_size = 500
                with patch.object(store, 'get_checkpoint', wraps=store.get_checkpoint) as checkpoint_reads:
                    with self.assertLogs('alertad.worker', level='INFO') as logs:
                        worker.ingest_available()
                    self.assertEqual(checkpoint_reads.call_count, 1)
            messages = [message for message in logs.output if 'worker_metrics' in message]
            self.assertEqual(len(messages), 1)
            self.assertIn('events_persisted=2 ', messages[0])
            self.assertIn('database_busy_retries=0', messages[0])
            self.assertEqual(store.get_checkpoint(worker.source.source).sequence, 4)
            self.assertEqual(store.event_count(), 4)

    def test_progress_is_throttled_using_monotonic_time(self):
        with tempfile.TemporaryDirectory() as folder:
            elapsed = [0.0]
            with patch('alertad.worker.time.monotonic', side_effect=lambda: elapsed[0]):
                worker, _ = busy_helpers.DatabaseBusyTests().make_worker(folder)
                with patch('alertad.worker.LOGGER.info') as info:
                    for instant in (0, 59, 60, 61, 119, 120):
                        elapsed[0] = instant
                        worker._log_progress_if_due()
                self.assertEqual(info.call_count, 2)

    def test_authentication_branch_also_reports_progress(self):
        with tempfile.TemporaryDirectory() as folder:
            elapsed = [0.0]
            with patch('alertad.worker.time.monotonic', side_effect=lambda: elapsed[0]):
                worker, store = busy_helpers.DatabaseBusyTests().make_worker(
                    folder, source=FakeSource([authentication_xml(record=i) for i in (1, 2)])
                )
                store.sync_monitored_accounts([dict(SID=SID, SamAccountName='svc.test', Enabled=True)])

                class Scope:
                    accounts = {SID: {'SamAccountName': 'svc.test'}}
                    def refresh_scope(self):
                        pass
                    def resolve_account(self, event):
                        return SID

                worker.lockouts = Scope()
                original = store.add_authentication_event

                def add(*args, **kwargs):
                    result = original(*args, **kwargs)
                    elapsed[0] += 61
                    return result

                with patch.object(store, 'add_authentication_event', side_effect=add):
                    with self.assertLogs('alertad.worker', level='INFO') as logs:
                        worker.ingest_available()
                self.assertTrue(any('events_persisted=1 ' in line for line in logs.output))
                self.assertEqual(worker.metrics.events_persisted, 2)
                self.assertEqual(store.get_checkpoint(worker.source.source).sequence, 2)


if __name__ == '__main__':
    unittest.main()
