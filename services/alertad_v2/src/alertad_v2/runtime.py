"""Finite orchestration and sanitized health, for isolated HML only."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from uuid import uuid4

from .capture import is_database_busy
from .contracts import CaptureBusy
from .detection import EventProcessor, stamp
from .windows_source import Scope
from .retention import RetentionManager


def load_scope(path):
    path = Path(path)
    if path.stat().st_size > 5_000_000:
        raise ValueError('scope file too large')
    body = json.loads(path.read_text(encoding='utf-8-sig'))
    return parse_scope(body)


def parse_scope(body):
    """Same scope validation for file and SQL adapters; never expands access."""
    if not isinstance(body, dict) or body.get('assinatura') != 'AlertAD-Autenticacoes':
        raise ValueError('invalid scope signature')
    rows = body.get('contas')
    if not isinstance(rows, list) or len(rows) > 10000:
        raise ValueError('invalid scope accounts')
    accounts = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid scope entry')
        if row.get('Enabled') is True:
            sid = row.get('SID')
            if not isinstance(sid, str) or sid.upper() in accounts:
                raise ValueError('invalid or repeated scope SID')
            accounts[sid.upper()] = row.get('SamAccountName')
    domains = {body.get('dominioDns'), body.get('dominioNetbios')}
    ou = body.get('ouSistemas')
    if isinstance(ou, str):
        dns = '.'.join(part.strip()[3:] for part in ou.split(',') if part.strip().upper().startswith('DC='))
        if dns:
            domains.update((dns, dns.split('.')[0]))
    return Scope(accounts, domains=tuple(value for value in domains if isinstance(value, str) and value.strip()))


def write_health(path, body):
    path = Path(path)
    # The same local-path owner protects this directory before Runtime starts.
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(body, stream, separators=(',', ':'), ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.01)
    finally:
        temporary.unlink(missing_ok=True)


def read_health(path, *, now, stale_seconds=90):
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError('invalid health file size')
    body = json.loads(path.read_text(encoding='utf-8'))
    return health_view(body, now=now, stale_seconds=stale_seconds)


def health_view(body, *, now, stale_seconds=90):
    body = dict(body)
    age = (now - datetime.fromisoformat(body['heartbeat_utc'])).total_seconds()
    body['stale'] = body.get('status') != 'stopped' and (age < -5 or age > stale_seconds)
    if body['stale']:
        body['status'] = 'heartbeat_expired'
    return body


class Runtime:
    def __init__(self, controller, effects, health_path, *, free_bytes=None,
                 minimum_free_bytes=256 * 1024 ** 2, max_pending=1000000,
                 recover=True, clock=None, directory=None,
                 processing_seconds=0.1, processing_batches=4,publication=None,persistence=None):
        if type(minimum_free_bytes) is not int or minimum_free_bytes < 0:
            raise ValueError('invalid disk reserve')
        if type(max_pending) is not int or max_pending < 1000:
            raise ValueError('invalid queue limit')
        if isinstance(processing_seconds, bool) or not isinstance(processing_seconds, (int, float)) or not 0 < processing_seconds <= 1:
            raise ValueError('invalid processing time budget')
        if type(processing_batches) is not int or not 1 <= processing_batches <= 10:
            raise ValueError('invalid processing batch budget')
        self.processing_seconds, self.processing_batches = processing_seconds, processing_batches
        self.controller, self.journal, self.effects = controller, controller.journal, effects
        self.processor = EventProcessor(self.journal, effects)
        self.persistence = persistence
        self.retention = persistence.retention if persistence is not None else RetentionManager(self.journal,effects)
        self.health_path = None if persistence is not None else Path(health_path)
        if persistence is None and self.health_path.parent.resolve() != self.journal.path.parent:
            raise ValueError('health must belong to the isolated state directory')
        self.free_bytes = free_bytes or (persistence.free_bytes if persistence is not None else lambda: shutil.disk_usage(self.journal.path.parent).free)
        self.minimum_free_bytes, self.max_pending = minimum_free_bytes, max_pending
        self.recover, self.clock = recover, clock
        self.directory = directory
        self.publication=publication
        self.rounds = self.processed = self.busy_retries = 0
        self.captured = self.duplicates = 0
        self.lane_captured = {'recent': 0, 'recovery': 0}
        self.latest_occurrence = {'recent': None, 'recovery': None}
        self.source_failure_steps = {'recent': 0, 'recovery': 0}
        self.last_recent_read_utc = None
        self._health = {}

    def _publish(self, status, now, **extra):
        body = {'heartbeat_utc': stamp(now), 'mode': 'hml_no_external_delivery', 'status': status,
                'rounds': self.rounds, 'processed_entries': self.processed,
                'database_busy_retries': self.busy_retries,
                'captured_entries': self.captured, 'duplicate_entries': self.duplicates,
                'last_recent_read_utc': self.last_recent_read_utc,
                'lane_captured_entries': dict(self.lane_captured),
                'latest_seen_occurrence_utc': dict(self.latest_occurrence),
                'source_failure_steps': dict(self.source_failure_steps),
                'external_messages': 0, 'context_complete': False, 'recovery_enabled': self.recover}
        body['retention']=self.retention.health()
        body.update(extra)
        if self.directory is not None:
            body['directory'] = self.directory.health()
        if self.publication is not None:
            body['publication']=self.publication.health()
        if self.persistence is not None:
            self.persistence.write_health(body)
        else:
            write_health(self.health_path, body)
        self._health = body
        return body

    def start(self, *, now):
        self._publish('starting', now)
        try:
            self.controller.resume()
        except Exception:
            self._publish('start_failed', now)
            raise
        return self._publish('recovering', now, coverage=self.controller.coverage())

    def _drain(self, now):
        started = time.monotonic()
        for index in range(self.processing_batches):
            if index and time.monotonic()-started >= self.processing_seconds:
                break
            instant = max(now, self.clock()) if self.clock else now
            processed = self.processor.process_once(now=instant)
            self.processed += processed
            if processed == 0:
                break

    def step(self, *, now):
        self._publish('running', now)
        try:
            free = self.free_bytes()
            counts = self.journal.pending_counts()
            if free < self.minimum_free_bytes:
                self.retention.step(now=now,free_bytes=free)
                # No new source read or source acknowledgement under pressure.
                # Disk-pressure recovery/retention requires operator action.
                return self._publish('storage_pressure', now, free_bytes=free, pending=counts)
            if sum(counts.values()) > self.max_pending - 1000:
                # Queue pressure pauses capture but keeps draining confirmed
                # entries. Unlike disk pressure, it must not deadlock recovery.
                processing_at = max(now, self.clock()) if self.clock else now
                try:
                    self._drain(processing_at)
                except (sqlite3.OperationalError, CaptureBusy) as exc:
                    if not is_database_busy(exc):
                        raise
                    self.busy_retries += 1
                return self._publish('queue_pressure', self.clock() if self.clock else now,
                                     free_bytes=free, pending=self.journal.pending_counts())
            status = 'recovering'
            capture = self.controller.step(recover=self.recover)
            for lane, result in capture.items():
                if result.receipt:
                    self.captured += result.receipt.inserted
                    self.duplicates += result.receipt.repeated
                    self.lane_captured[lane] += result.receipt.inserted
                if result.newest_occurrence_utc:
                    current = self.latest_occurrence[lane]
                    self.latest_occurrence[lane] = max(current, result.newest_occurrence_utc) if current else result.newest_occurrence_utc
                if result.source_error or result.status in {'source_unavailable', 'coverage_gap'}:
                    self.source_failure_steps[lane] += 1
            recent = capture['recent']
            if recent.status in {'captured', 'idle'} and recent.pages_read > 0 and recent.source_error is None:
                self.last_recent_read_utc = stamp(self.clock() if self.clock else now)
            if any(row.status == 'database_busy' for row in capture.values()):
                status = 'database_busy'
                self.busy_retries += 1
            elif any(row.status in {'source_unavailable', 'coverage_gap'} for row in capture.values()):
                status = 'source_degraded'
            processing_at = max(now, self.clock()) if self.clock else now
            try:
                self._drain(processing_at)
            except (sqlite3.OperationalError, CaptureBusy) as exc:
                if not is_database_busy(exc):
                    raise
                self.busy_retries += 1
                status = 'database_busy'
            self.rounds += 1
            self.retention.step(now=self.clock() if self.clock else now,free_bytes=free)
            coverage = self.controller.coverage()
            if status == 'recovering' and coverage['source_contiguous']:
                status = 'capturing'
            elif status == 'recovering' and not coverage['recovering_ranges'] and coverage['gaps']:
                status = 'capturing_with_gaps'
            reader_health = getattr(self.controller.source, 'health', None)
            return self._publish(status, self.clock() if self.clock else now,
                pending=self.journal.pending_counts(), free_bytes=free, coverage=coverage,
                capture={key: value.status for key, value in capture.items()},
                reader=reader_health() if reader_health else {'status': 'simulated'})
        except Exception as exc:
            code = getattr(exc, 'sqlite_errorcode', None)
            self._publish('fatal', self.clock() if self.clock else now,
                          error_type=type(exc).__name__, sqlite_code=code if type(code) is int else None)
            raise

    def stop(self, *, now, reason='requested'):
        if reason not in {'requested','duration_elapsed','retained_recovery_drained'}:
            raise ValueError('invalid stop reason')
        return self._publish('stopped', now, pending=self.journal.pending_counts(), coverage=self.controller.coverage(), stop_reason=reason)
