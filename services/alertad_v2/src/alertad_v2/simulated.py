"""Deterministic source for tests and local demonstrations; never reads Windows."""
from uuid import uuid4

from .capture import SourceUnavailable
from .contracts import Cursor, SourcePage
from .recovery import SourceSnapshot, CoverageGap


class SimulatedLog:
    def __init__(self, events=(), *, page_size=31):
        self.events = list(events)
        self.page_size = page_size
        self.generation = uuid4().hex
        self.oldest = 0
        self.fail_recent = False

    def extend(self, events):
        self.events.extend(events)

    def reset(self, events=()):
        self.events = list(events)
        self.generation = uuid4().hex
        self.oldest = 0

    def evict_before(self, offset):
        self.oldest = offset

    def snapshot(self):
        return SourceSnapshot(self.generation, str(len(self.events)) if self.events else None,
                              str(self.oldest + 1) if self.events else None)

    def open_range(self, *, generation, through, first=None):
        parent = self
        class Range:
            def read_after(self, cursor, *, max_events, max_bytes):
                if parent.generation != generation:
                    raise CoverageGap('source generation changed')
                if through is None and parent.fail_recent:
                    raise SourceUnavailable('synthetic source unavailable')
                offset = int(cursor.position) if cursor else parent.oldest
                if cursor is None and first is not None and str(offset + 1) != first:
                    raise CoverageGap('first retained position changed')
                if offset < parent.oldest:
                    raise CoverageGap('position no longer retained')
                end = min(len(parent.events), int(through)) if through else len(parent.events)
                rows, size = [], 0
                for event in parent.events[offset:min(end, offset + max_events, offset + parent.page_size)]:
                    if size + event.byte_size > max_bytes:
                        break
                    rows.append(event)
                    size += event.byte_size
                position = offset + len(rows)
                next_cursor = Cursor(str(position), generation, (cursor.sequence if cursor else 0) + len(rows)) if rows else cursor
                return SourcePage(tuple(rows), next_cursor, position < end)
        return Range()
