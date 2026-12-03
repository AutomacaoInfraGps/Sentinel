"""Bounded native-reader subprocess; only source RPCs, no database in the child."""
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import multiprocessing
import time

from .capture import SourceUnavailable
from .contracts import Cursor, Envelope, SourcePage
from .recovery import CoverageGap, SourceSnapshot


MAX_MESSAGE = 4_194_304


def _send(pipe, body):
    raw = json.dumps(body, separators=(',', ':'), ensure_ascii=True).encode('utf-8')
    if len(raw) > MAX_MESSAGE:
        raise ValueError('source response too large')
    pipe.send_bytes(raw)


def _child(pipe, factory):
    try:
        source = factory()
        _send(pipe, {'status': 'ready'})
        while True:
            request = json.loads(pipe.recv_bytes(MAX_MESSAGE))
            try:
                if request['operation'] == 'snapshot':
                    result = asdict(source.snapshot())
                elif request['operation'] == 'read':
                    cursor = Cursor(**request['cursor']) if request['cursor'] else None
                    page = source.open_range(generation=request['generation'], through=request['through'], first=request.get('first')).read_after(
                        cursor, max_events=request['max_events'], max_bytes=request['max_bytes'])
                    result = {'events': [{'event_key': event.event_key, 'occurred_at': event.occurred_at.isoformat(),
                                          'payload_json': event.payload_json} for event in page.events],
                              'next_cursor': asdict(page.next_cursor) if page.next_cursor else None,
                              'has_more': page.has_more}
                else:
                    raise ValueError('unsupported source request')
                _send(pipe, {'status': 'ok', 'result': result})
            except CoverageGap as exc:
                _send(pipe, {'status': 'coverage_gap', 'reason': exc.reason_code})
            except SourceUnavailable as exc:
                import re
                reason = str(exc)
                if not re.fullmatch(r'((?:native_read_failed|snapshot_failed)_(?:[0-9]+|unknown)|pywin32_required|windows_required)', reason):
                    reason = 'native_source_failed'
                _send(pipe, {'status': 'source_unavailable', 'reason': reason})
            except Exception:
                _send(pipe, {'status': 'source_failed'})
    except (EOFError, OSError):
        pass
    except Exception:
        # Never print native exception messages or configuration to stderr.
        try:
            _send(pipe, {'status': 'source_failed'})
        except (OSError, ValueError):
            pass
    finally:
        pipe.close()


@dataclass(frozen=True)
class WindowsLogFactory:
    def __call__(self):
        from .windows_source import WindowsLog
        return WindowsLog()


class IsolatedLog:
    def __init__(self, factory, *, timeout=3.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not 0.1 <= timeout <= 10:
            raise ValueError('invalid native timeout')
        self.factory, self.timeout = factory, timeout
        self._process = self._pipe = None
        self._status, self._last_error = 'stopped', None
        self._failures, self._retry_at = 0, 0.0

    def health(self):
        return {'status': self._status, 'last_error': self._last_error,
                'failures': self._failures, 'alive': bool(self._process and self._process.is_alive())}

    def _dispose(self):
        if self._pipe:
            self._pipe.close()
            self._pipe = None
        if self._process:
            if self._process.is_alive():
                self._process.terminate()
            self._process.join(timeout=0.5)
            if self._process.is_alive():
                self._process.kill()
                self._process.join(timeout=0.5)
            self._process.close()
            self._process = None

    def close(self):
        self._dispose()
        self._status = 'stopped'

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _fail(self, reason):
        self._dispose()
        self._status, self._last_error = 'unavailable', reason
        self._failures += 1
        self._retry_at = time.monotonic() + min(30.0, 2 ** min(self._failures, 5))
        raise SourceUnavailable(reason)

    def _receive(self):
        if not self._pipe.poll(self.timeout):
            self._fail('native_timeout')
        return json.loads(self._pipe.recv_bytes(MAX_MESSAGE))

    def _start(self):
        if self._process and self._process.is_alive():
            return
        if time.monotonic() < self._retry_at:
            raise SourceUnavailable('native_restart_backoff')
        self._dispose()
        context = multiprocessing.get_context('spawn')
        parent, child = context.Pipe(duplex=True)
        self._pipe = parent
        self._process = context.Process(target=_child, args=(child, self.factory), daemon=True)
        try:
            self._process.start()
        finally:
            child.close()
        if self._receive().get('status') != 'ready':
            self._fail('native_start_failed')

    def _rpc(self, request):
        try:
            self._start()
            _send(self._pipe, request)
            response = self._receive()
        except SourceUnavailable:
            raise
        except (OSError, EOFError, ValueError, TypeError):
            self._fail('native_process_failed')
        status = response.get('status')
        if status == 'coverage_gap':
            raise CoverageGap(response.get('reason', 'position_not_retained'))
        if status != 'ok':
            self._fail(response.get('reason', 'native_source_failed'))
        self._status, self._last_error, self._failures = 'ready', None, 0
        return response['result']

    def snapshot(self):
        result = self._rpc({'operation': 'snapshot'})
        return SourceSnapshot(**result)

    def open_range(self, *, generation, through, first=None):
        parent = self
        class Range:
            def read_after(self, cursor, *, max_events, max_bytes):
                value = parent._rpc({'operation': 'read', 'generation': generation, 'through': through, 'first': first,
                    'cursor': asdict(cursor) if cursor else None, 'max_events': max_events, 'max_bytes': max_bytes})
                events = tuple(Envelope(row['event_key'], datetime.fromisoformat(row['occurred_at']), row['payload_json']) for row in value['events'])
                return SourcePage(events, Cursor(**value['next_cursor']) if value['next_cursor'] else None, value['has_more'])
        return Range()
