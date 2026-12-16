import hashlib
from pathlib import Path
import tempfile
import unittest

from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.recovery import RecoveryController
from alertad_v2.recovery_summary import summarize_recovery
from alertad_v2.simulated import SimulatedLog
from tests.test_detection import auth


class RecoverySummaryTests(unittest.TestCase):
    def test_metadata_review_is_readonly_and_does_not_expose_positions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'capture.db'
            with SqliteCaptureJournal(path) as store:
                controller = RecoveryController(store, SimulatedLog([auth('one')]), source_name='private-source')
                controller.resume()
                streams = controller.streams()
                historical = next(row for row in streams if row['lane']=='recovery')
                with store._transaction():
                    controller._gap(historical, 'head_not_retained')
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            result = summarize_recovery(path)
            self.assertEqual(result['gap_reasons'], {'head_not_retained':1})
            self.assertNotIn('private-source', str(result))
            self.assertNotIn('lower_position', str(result))
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_semantically_equal_upper_boundary_is_visible_without_raw_bookmark(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'capture.db'
            with SqliteCaptureJournal(path) as store:
                controller = RecoveryController(store, SimulatedLog([auth('one')]), source_name='private')
                controller.resume()
                row = next(item for item in controller.streams() if item['lane']=='recovery')
                upper = '<BookmarkList><Bookmark Channel="ForwardedEvents" RecordId="10"/></BookmarkList>'
                equivalent = '<BookmarkList><Bookmark RecordId="10" Channel="ForwardedEvents"/></BookmarkList>'
                store._connection.execute('UPDATE capture_streams SET upper_position=? WHERE stream_id=?', (upper,row['stream_id']))
                store._connection.execute('INSERT INTO capture_checkpoints VALUES(?,?,?,?,?,?,?)',
                    (row['stream_id'],'recovery',equivalent,row['generation'],1,'2026-12-03T12:00:00+00:00','synthetic'))
            item = next(row for row in summarize_recovery(path)['streams'] if row['lane']=='recovery')
            self.assertFalse(item['upper_token_equal'])
            self.assertTrue(item['upper_position_equivalent'])
