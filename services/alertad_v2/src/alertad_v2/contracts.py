from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import json
from typing import Protocol


MAX_BATCH_EVENTS = 500
MAX_EVENT_BYTES = 65_536


class CaptureBusy(RuntimeError):
    """Storage confirmed no commit while its write budget/lease was unavailable."""


class Lane(StrEnum):
    RECENT = 'recent'
    RECOVERY = 'recovery'


def nonempty(value: str, name: str, maximum: int = 512) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(name + ' must be a bounded nonempty string')


@dataclass(frozen=True)
class Cursor:
    """Opaque source position; sequence is local to this stream generation."""
    position: str
    generation: str
    sequence: int

    def __post_init__(self):
        nonempty(self.position, 'position', 65_536)
        nonempty(self.generation, 'generation')
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError('sequence must be a nonnegative integer')


@dataclass(frozen=True)
class Envelope:
    """Canonical evidence only; receipt time belongs to capture metadata."""
    event_key: str
    occurred_at: datetime
    payload_json: str
    digest: str = field(init=False)
    byte_size: int = field(init=False)

    def __post_init__(self):
        nonempty(self.event_key, 'event_key', 256)
        if not isinstance(self.occurred_at, datetime) or self.occurred_at.utcoffset() is None:
            raise ValueError('occurred_at must include timezone')
        if not isinstance(self.payload_json, str) or len(self.payload_json.encode('utf-8')) > MAX_EVENT_BYTES:
            raise ValueError('payload exceeds event limit')
        def invalid_constant(value):
            raise ValueError('nonfinite JSON value')
        payload = json.loads(self.payload_json, parse_constant=invalid_constant)
        if not isinstance(payload, dict):
            raise ValueError('payload must be a JSON object')
        canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        occurred = self.occurred_at.astimezone(timezone.utc)
        evidence = (occurred.isoformat() + '\n' + canonical).encode('utf-8')
        if len(evidence) > MAX_EVENT_BYTES:
            raise ValueError('canonical evidence exceeds event limit')
        object.__setattr__(self, 'payload_json', canonical)
        object.__setattr__(self, 'occurred_at', occurred)
        object.__setattr__(self, 'digest', hashlib.sha256(evidence).hexdigest())
        object.__setattr__(self, 'byte_size', len(evidence))


@dataclass(frozen=True)
class CaptureBatch:
    source: str
    lane: Lane
    expected: Cursor | None
    next_cursor: Cursor
    events: tuple[Envelope, ...]
    digest: str = field(init=False)

    def __post_init__(self):
        nonempty(self.source, 'source')
        if not isinstance(self.lane, Lane):
            raise ValueError('lane must be explicit')
        if not isinstance(self.next_cursor, Cursor) or (self.expected is not None and not isinstance(self.expected, Cursor)):
            raise ValueError('batch positions must be explicit cursors')
        if not isinstance(self.events, tuple) or not 1 <= len(self.events) <= MAX_BATCH_EVENTS:
            raise ValueError('batch must contain 1..500 events')
        if any(not isinstance(event, Envelope) for event in self.events):
            raise ValueError('invalid event envelope')
        if self.expected is not None and self.next_cursor.generation != self.expected.generation:
            raise ValueError('generation change requires an explicit recovery operation')
        expected_sequence = self.expected.sequence if self.expected else 0
        if self.next_cursor.sequence != expected_sequence + len(self.events):
            raise ValueError('cursor advance must match captured source positions')
        def position(cursor):
            return (cursor.position, cursor.generation, cursor.sequence) if cursor else None
        identity = json.dumps([
            self.source, self.lane, position(self.expected), position(self.next_cursor),
            [(event.event_key, event.digest) for event in self.events],
        ], separators=(',', ':'), ensure_ascii=True).encode('utf-8')
        object.__setattr__(self, 'digest', hashlib.sha256(identity).hexdigest())


@dataclass(frozen=True)
class CaptureReceipt:
    inserted: int
    repeated: int
    cursor: Cursor
    replayed_receipt: bool = False


@dataclass(frozen=True)
class PendingEvent:
    envelope: Envelope
    lane: Lane
    captured_at: datetime


@dataclass(frozen=True)
class SourcePage:
    events: tuple[Envelope, ...]
    next_cursor: Cursor | None
    has_more: bool


class Source(Protocol):
    def read_after(self, cursor: Cursor | None, *, max_events: int, max_bytes: int) -> SourcePage: ...


class CaptureJournal(Protocol):
    def checkpoint(self, source: str, lane: Lane) -> Cursor | None: ...
    def append(self, batch: CaptureBatch) -> CaptureReceipt: ...


class ScopeAccessError(LookupError):
    """Requested account is outside the active monitoring scope."""
