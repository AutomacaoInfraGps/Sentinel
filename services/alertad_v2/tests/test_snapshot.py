import hashlib
from pathlib import Path
import tempfile
import unittest

from alertad_v2.detection import EffectStore
from alertad_v2.directory_tasks import DirectoryTasks
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.runtime import write_health
from alertad_v2.snapshot import backup_state
from tests.test_capture_journal import NOW, batch
from tests.test_detection import auth, pending


class SnapshotTests(unittest.TestCase):
    def state(self, root):
        with SqliteCaptureJournal(root/'capture.db') as store:
            store.append(batch([1, 2]))
        with EffectStore(root/'effects.db') as store:
            store.apply(pending(auth('one')), now=NOW)
        with DirectoryTasks(root/'directory.db') as store:
            store.sync_accounts(('service-a',))
            store.plan_day(now=NOW)
        write_health(root/'health.json', {'heartbeat_utc':NOW.isoformat(), 'status':'stopped',
                                        'directory':{'status':'stopped'}})

    def test_consistent_copy_preserves_data_and_does_not_change_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'state'
            root.mkdir()
            self.state(root)
            before = {path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in root.glob('*.db')}
            result = backup_state(root, Path(folder)/'backups')
            copy = Path(result['backup_directory'])
            self.assertEqual(result['databases'], ['capture.db','effects.db','directory.db'])
            self.assertFalse(result['source_changed'])
            for name, digest in before.items():
                self.assertEqual(hashlib.sha256((root/name).read_bytes()).hexdigest(), digest)
            with SqliteCaptureJournal(copy/'capture.db') as store:
                self.assertEqual(store.pending_counts()['recent'], 2)
            with EffectStore(copy/'effects.db') as store:
                self.assertEqual(store.account('service-a')['failures_total'], 1)

    def test_active_run_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'state'
            root.mkdir()
            self.state(root)
            write_health(root/'health.json', {'heartbeat_utc':NOW.isoformat(), 'status':'running'})
            with self.assertRaises(ValueError):
                backup_state(root, Path(folder)/'backups')
            self.assertFalse((Path(folder)/'backups').exists())

    def test_foreign_database_is_refused_before_creating_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)/'state'
            root.mkdir()
            self.state(root)
            (root/'effects.db').write_bytes(b'not a V2 database')
            with self.assertRaises(ValueError):
                backup_state(root, Path(folder)/'backups')
            self.assertFalse((Path(folder)/'backups').exists())
