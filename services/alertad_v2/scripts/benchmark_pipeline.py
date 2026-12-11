"""Synthetic capture + incremental effects, always in temporary local databases."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from alertad_v2.capture import BatchCollector
from alertad_v2.contracts import Cursor, Envelope, Lane, SourcePage
from alertad_v2.detection import EffectStore, EventProcessor
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.integrated import IntegratedEffects


class Source:
    def __init__(self, count, now):
        self.count, self.now = count, now

    def read_after(self, cursor, *, max_events, max_bytes):
        offset = cursor.sequence if cursor else 0
        end = min(self.count, offset + max_events, offset + 31)
        events = []
        size = 0
        for number in range(offset, end):
            event = Envelope('synthetic-' + str(number), self.now - timedelta(seconds=number % 100), json.dumps({
                'kind': 'authentication', 'event_id': 4771, 'outcome': 'failure',
                'account_id': 'synthetic-' + str(number % 100), 'account_name': 'synthetic-' + str(number % 100)}))
            if size + event.byte_size > max_bytes:
                break
            events.append(event)
            size += event.byte_size
        position = offset + len(events)
        next_cursor = Cursor(str(position), 'synthetic', position) if events else cursor
        return SourcePage(tuple(events), next_cursor, position < self.count)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, default=10000)
    parser.add_argument('--integrated',action='store_true')
    args = parser.parse_args()
    if not 1 <= args.events <= 1000000:
        parser.error('events must be 1..1000000')
    now = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory(prefix='alertad-v2-pipeline-') as folder:
        with SqliteCaptureJournal(Path(folder) / 'capture.db') as journal, (IntegratedEffects if args.integrated else EffectStore)(Path(folder) / 'effects.db') as effects:
            collector = BatchCollector(journal, Source(args.events, now), source_name='synthetic', lane=Lane.RECENT)
            processor = EventProcessor(journal, effects)
            done, durations = 0, []
            started = time.perf_counter()
            while done < args.events:
                before = time.perf_counter()
                collector.collect_once()
                done += processor.process_once(now=now)
                durations.append(time.perf_counter() - before)
            elapsed = time.perf_counter() - started
            assert done == args.events and not any(journal.pending_counts().values())
            assert sum(effects.account('synthetic-' + str(i))['failures_total'] for i in range(min(args.events, 100))) == args.events
            print(json.dumps({'mode': 'synthetic_capture_and_effects', 'events': done,
                'elapsed_seconds': round(elapsed, 3), 'events_per_second': round(done / elapsed, 1),
                'batch_p95_seconds': round(sorted(durations)[int((len(durations) - 1) * .95)], 4),
                'alerts': len(effects.alerts()), 'internal_outbox': len(effects.outbox()),
                'external_messages': 0, 'journal_mode': 'delete', 'synchronous': 'FULL',
                'limitation': 'Temporary synthetic notebook benchmark; excludes native Windows, AD, Graph and web.'}, indent=2))


if __name__ == '__main__':
    main()
