"""Finite read-only Windows probe. No database, worker, AD or delivery client."""
import json
import multiprocessing
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from alertad_v2.capture import SourceUnavailable
from alertad_v2.contracts import Cursor
from alertad_v2.isolation import IsolatedLog, WindowsLogFactory
from alertad_v2.recovery import CoverageGap


def main():
    factory = WindowsLogFactory()
    started = time.monotonic()
    with IsolatedLog(factory, timeout=10) as source:
        try:
            snapshot = source.snapshot()
            historical = source.open_range(generation=snapshot.generation, through=snapshot.tail, first=snapshot.head)
            page = historical.read_after(None, max_events=31, max_bytes=1048576)
            recent_cursor = Cursor(snapshot.tail, snapshot.generation, 0) if snapshot.tail else None
            recent = source.open_range(generation=snapshot.generation, through=None).read_after(
                recent_cursor, max_events=31, max_bytes=1048576)
            result = {'status': 'OK', 'native_page_limit': 31, 'historical_page_events': len(page.events),
                      'recent_page_events': len(recent.events), 'empty_snapshot': snapshot.tail is None,
                      'elapsed_seconds': round(time.monotonic() - started, 3),
                      'database_opened': False, 'worker_started': False, 'messages_sent': False}
            print(json.dumps(result, indent=2))
            return 0
        except CoverageGap:
            print(json.dumps({'status': 'coverage_gap', 'database_opened': False, 'worker_started': False}))
            return 2
        except SourceUnavailable:
            print(json.dumps({'status': 'source_unavailable', 'reader': source.health(),
                              'database_opened': False, 'worker_started': False}))
            return 1


if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
