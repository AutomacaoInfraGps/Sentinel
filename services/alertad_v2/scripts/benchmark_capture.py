"""Synthetic capture bench. Always uses a temporary database, never a supplied one."""
from datetime import datetime, timedelta, timezone
import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from alertad_v2.capture import BatchCollector
from alertad_v2.contracts import Cursor, Envelope, Lane, SourcePage
from alertad_v2.journal import SqliteCaptureJournal


class SyntheticSource:
    def __init__(self, count, page_size):
        self.count = count
        self.page_size = page_size
        self.calls = 0
        self.start = datetime(2026, 12, 3, tzinfo=timezone.utc)

    def read_after(self, cursor, *, max_events, max_bytes):
        self.calls += 1
        offset = cursor.sequence if cursor else 0
        events = []
        size = 0
        for number in range(offset, min(self.count, offset + max_events, offset + self.page_size)):
            event = Envelope('synthetic-' + str(number), self.start + timedelta(microseconds=number),
                json.dumps({'event_id': 4771, 'account': 'synthetic-' + str(number % 100), 'status': '0x18'}))
            if size + event.byte_size > max_bytes:
                break
            events.append(event)
            size += event.byte_size
        end = offset + len(events)
        position = Cursor('position-' + str(end), 'synthetic-bench', end) if events else cursor
        return SourcePage(tuple(events), position, end < self.count)


class BenchJournal(SqliteCaptureJournal):
    def __init__(self, *args, **kwargs):
        self.commits = 0
        super().__init__(*args, **kwargs)

    def _commit(self):
        super()._commit()
        self.commits += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, default=100000)
    parser.add_argument('--batch', type=int, default=500)
    parser.add_argument('--source-page', type=int, default=31)
    args = parser.parse_args()
    if not 1 <= args.events <= 1000000 or not 1 <= args.batch <= 500 or not 1 <= args.source_page <= 500:
        parser.error('events must be 1..1000000; batch and source-page must be 1..500')
    durations = []
    inserted = 0
    with tempfile.TemporaryDirectory(prefix='alertad-v2-bench-') as folder:
        with BenchJournal(Path(folder) / 'synthetic.db') as journal:
            initial_commits = journal.commits
            source = SyntheticSource(args.events, args.source_page)
            collector = BatchCollector(journal, source, source_name='synthetic-source',
                lane=Lane.RECENT, max_events=args.batch, max_seconds=5)
            tracemalloc.start()
            started = time.perf_counter()
            while inserted < args.events:
                batch_started = time.perf_counter()
                result = collector.collect_once()
                durations.append(time.perf_counter() - batch_started)
                if result.receipt is None:
                    raise RuntimeError('synthetic capture did not confirm a batch')
                inserted += result.receipt.inserted
            elapsed = time.perf_counter() - started
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            checkpoint = journal.checkpoint('synthetic-source', Lane.RECENT)
            assert inserted == args.events == checkpoint.sequence == journal.pending_counts()[Lane.RECENT]
            print(json.dumps({
                'mode': 'synthetic_capture_only', 'events': inserted,
                'batch_limit': args.batch, 'simulated_source_page': args.source_page,
                'source_calls': source.calls, 'capture_commits': journal.commits - initial_commits,
                'elapsed_seconds': round(elapsed, 3), 'events_per_second': round(inserted / elapsed, 1),
                'batch_p95_seconds': round(sorted(durations)[int((len(durations) - 1) * .95)], 4),
                'python_peak_mib': round(peak / 1024 ** 2, 2),
                'journal_mode': 'delete', 'synchronous': 'FULL',
                'excludes': ['Windows Event Log API', 'security detection', 'AD', 'Graph', 'web'],
                'limitation': 'Local bench capacity is not Rigel throughput or alert latency.',
            }, indent=2))


if __name__ == '__main__':
    main()
