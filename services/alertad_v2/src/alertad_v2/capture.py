"""Finite capture steps; no service loop, directory queries or notifications."""
from __future__ import annotations

from dataclasses import dataclass
import sqlite3
import time
from typing import Callable

from .contracts import (
    CaptureBatch, CaptureBusy, CaptureJournal, CaptureReceipt, Lane, MAX_BATCH_EVENTS,
    MAX_EVENT_BYTES, Source, SourcePage, nonempty,
)


class SourceUnavailable(RuntimeError):
    """A source adapter may request a retry without advancing its cursor."""


class SourceContractError(RuntimeError):
    pass


@dataclass(frozen=True)
class CaptureStep:
    status: str
    receipt: CaptureReceipt | None = None
    pages_read: int = 0
    source_error: str | None = None
    newest_occurrence_utc: str | None = None


def is_database_busy(exc: sqlite3.OperationalError) -> bool:
    if isinstance(exc, CaptureBusy):
        return True
    code = getattr(exc, 'sqlite_errorcode', None)
    return isinstance(code, int) and (code & 255) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


class BatchCollector:
    def __init__(
        self, journal: CaptureJournal, source: Source, *, source_name: str, lane: Lane,
        max_events: int = MAX_BATCH_EVENTS, max_bytes: int = 1_048_576,
        max_seconds: float = 0.25, clock: Callable[[], float] = time.monotonic,
    ):
        nonempty(source_name, 'source_name')
        if type(max_events) is not int or not 1 <= max_events <= MAX_BATCH_EVENTS:
            raise ValueError('invalid event budget')
        if type(max_bytes) is not int or not MAX_EVENT_BYTES <= max_bytes <= MAX_BATCH_EVENTS * MAX_EVENT_BYTES:
            raise ValueError('invalid byte budget')
        if not isinstance(max_seconds, (int, float)) or isinstance(max_seconds, bool) or not 0 < max_seconds <= 5:
            raise ValueError('invalid time budget')
        self.journal = journal
        self.source = source
        self.source_name = source_name
        self.lane = Lane(lane)
        self.max_events = max_events
        self.max_bytes = max_bytes
        self.max_seconds = max_seconds
        self.clock = clock
        self._pending: CaptureBatch | None = None
        self._source_error: str | None = None

    def _flush(self, pages: int) -> CaptureStep:
        assert self._pending is not None
        try:
            receipt = self.journal.append(self._pending)
        except (sqlite3.OperationalError, CaptureBusy) as exc:
            if not isinstance(exc, CaptureBusy) and not is_database_busy(exc):
                raise
            # Bounded in-memory retry; a crash instead re-reads the source from
            # its durable cursor. Never claim durable capture before the commit.
            return CaptureStep('database_busy', pages_read=pages, source_error=self._source_error)
        newest = max(event.occurred_at for event in self._pending.events).isoformat(timespec='microseconds')
        self._pending = None
        error = self._source_error
        self._source_error = None
        return CaptureStep('captured', receipt, pages, error, newest)

    def collect_once(self) -> CaptureStep:
        if self._pending is not None:
            return self._flush(0)
        expected = self.journal.checkpoint(self.source_name, self.lane)
        cursor = expected
        events = []
        size = 0
        pages = 0
        started = self.clock()
        while len(events) < self.max_events:
            if events and (self.clock() - started >= self.max_seconds or self.max_bytes - size < MAX_EVENT_BYTES):
                break
            remaining_events = self.max_events - len(events)
            remaining_bytes = self.max_bytes - size
            try:
                page = self.source.read_after(cursor, max_events=remaining_events, max_bytes=remaining_bytes)
            except SourceUnavailable as exc:
                if not events:
                    raise
                self._source_error = type(exc).__name__
                break
            pages += 1
            if not isinstance(page, SourcePage) or type(page.has_more) is not bool or not isinstance(page.events, tuple):
                raise SourceContractError('invalid source page')
            if not page.events:
                if page.has_more or page.next_cursor != cursor:
                    raise SourceContractError('empty page cannot advance or claim more events')
                break
            if len(page.events) > remaining_events:
                raise SourceContractError('source exceeded event budget')
            try:
                CaptureBatch(self.source_name, self.lane, cursor, page.next_cursor, page.events)
            except (ValueError, AttributeError, TypeError) as exc:
                raise SourceContractError('source returned discontinuous position') from exc
            page_size = sum(event.byte_size for event in page.events)
            if page_size > remaining_bytes:
                raise SourceContractError('source exceeded byte budget')
            events.extend(page.events)
            size += page_size
            cursor = page.next_cursor
            if not page.has_more:
                break
        if not events:
            return CaptureStep('idle', pages_read=pages)
        self._pending = CaptureBatch(self.source_name, self.lane, expected, cursor, tuple(events))
        return self._flush(pages)
