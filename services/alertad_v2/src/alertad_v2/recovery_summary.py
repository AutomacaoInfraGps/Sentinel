"""Read-only bounded review of capture metadata; no evidence/bookmark output."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time
import xml.etree.ElementTree as ET

from .windows_source import bookmark_identity


def equivalent(left, right):
    if left is None or right is None:
        return False
    if left == right:
        return True
    try:
        return bookmark_identity(left) == bookmark_identity(right)
    except (ValueError, ET.ParseError):
        return None


def summarize_recovery(path):
    path = Path(path).resolve(strict=True)
    with path.open('rb') as stream:
        header = stream.read(72)
    if header[:16] != b'SQLite format 3\0' or int.from_bytes(header[68:72], 'big') != 0x41445632:
        raise ValueError('not a V2 capture database')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=0.2)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        deadline = time.monotonic()+2
        connection.set_progress_handler(lambda: int(time.monotonic()>deadline), 1000)
        connection.execute('BEGIN')
        if connection.execute('PRAGMA user_version').fetchone()[0] != 3:
            raise ValueError('unsupported V2 capture schema')
        allowed = {'generation_changed','source_became_empty','position_not_retained','cursor_not_retained',
                   'upper_not_retained','head_not_retained','upper_not_reached'}
        gaps = {}
        for reason, count in connection.execute('SELECT reason,COUNT(*) FROM coverage_gaps GROUP BY reason'):
            label = reason if reason in allowed else 'other'
            gaps[label] = gaps.get(label, 0)+count
        rows = connection.execute('''SELECT s.ordinal,s.lane,s.status,s.lower_position,s.upper_position,s.first_position,
            c.position,c.sequence FROM capture_streams s LEFT JOIN capture_checkpoints c
            ON c.source=s.stream_id AND c.lane=s.lane ORDER BY s.ordinal DESC LIMIT 201''').fetchall()
        streams = []
        statuses = {'active','complete','gap','gap_recovering','gap_rebased'}
        for row in rows[:200]:
            streams.append({'stream_no':row['ordinal'], 'lane':row['lane'] if row['lane'] in {'recent','recovery'} else 'unknown',
                'status':row['status'] if row['status'] in statuses else 'unknown',
                'has_checkpoint':row['position'] is not None,
                'checkpoint_sequence':row['sequence'], 'seeded_start':row['lower_position'] is not None,
                'first_head_pinned':row['first_position'] is not None,
                'upper_token_equal':row['position']==row['upper_position'] if row['upper_position'] is not None else None,
                'upper_position_equivalent':equivalent(row['position'],row['upper_position']) if row['upper_position'] is not None else None})
        pending = {row[0]:row[1] for row in connection.execute('SELECT lane,pending FROM queue_counters')}
        return {'status':'OK', 'mode':'readonly_v2_recovery_summary', 'gap_reasons':gaps,
                'streams':streams, 'streams_truncated':len(rows)>200, 'pending':pending,
                'worker_started':False, 'messages_sent':False, 'database_changed':False}
