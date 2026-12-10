"""Isola cada pergunta WTS em um processo próprio, com limite de espera verificável."""
from dataclasses import asdict
import json
import subprocess
import sys
import time
from .process_guard import ProcessGuard
from .settings import PROJECT_ROOT
from .windows_sessions import Session, SessionError


def _events(output):
    if isinstance(output, bytes):
        output = output.decode('utf-8', errors='replace')
    result = []
    for line in (output or '')[:65536].splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        result.append({key: record[key] for key in ('event', 'session_id', 'response', 'code', 'winerror', 'at_monotonic') if key in record})
    return result


def bounded_question(session, requester, instruction=None, *, popen_factory=subprocess.Popen, guard_factory=ProcessGuard):
    process, guard = None, None
    diagnostics = []
    try:
        process = popen_factory([sys.executable, '-B', '-m', 'services.access_review_v1.session_notice'],
            cwd=PROJECT_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        guard = guard_factory(process)
        payload = json.dumps({'session': asdict(session), 'requester': requester, 'instruction': instruction})
        try:
            output, _ = process.communicate(payload, timeout=98)
        except subprocess.TimeoutExpired as exc:
            diagnostics = _events(exc.output)
            process.kill()  # Somente o filho criado para a pergunta; nunca a sessão ou outros processos.
            guard.close()
            guard = None
            try:
                output, _ = process.communicate(timeout=2)
                diagnostics = _events(output) or diagnostics
            except subprocess.TimeoutExpired:
                pass
            error = SessionError('SESSION_NOTICE_TIMEOUT')
            error.diagnostics = diagnostics
            started = next((event.get('at_monotonic') for event in diagnostics if event.get('event') == 'NATIVE_STARTED'), None)
            error.response_window_elapsed = isinstance(started, (int, float)) and time.monotonic() - started >= 90
            raise error from None
        diagnostics = _events(output)
        returned = [event for event in diagnostics if event.get('event') == 'NATIVE_RETURNED']
        if process.returncode != 0 or not returned:
            failures = [event for event in diagnostics if event.get('event') == 'FAILED']
            last = failures[-1] if failures else {}
            code = last.get('code') if last.get('code') in ('SESSION_QUERY_FAILED', 'SESSION_NOTICE_FAILED') else 'SESSION_NOTICE_FAILED'
            error = SessionError(code, last.get('winerror'))
            error.diagnostics = diagnostics
            raise error
        answer = returned[-1]
        started = next((event.get('at_monotonic') for event in diagnostics if event.get('event') == 'NATIVE_STARTED'), None)
        finished = answer.get('at_monotonic')
        if answer['response'] == 6 and isinstance(started, (int, float)) and isinstance(finished, (int, float)) and finished - started > 90:
            error = SessionError('SESSION_NOTICE_TIMEOUT')
            error.diagnostics = diagnostics
            error.response_window_elapsed = True
            raise error
        return answer['response']
    finally:
        if guard:
            guard.close()
        if process:
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()


def main():
    def emit(event, **fields):
        print(json.dumps({'event': event, 'at_monotonic': time.monotonic(), **fields}), flush=True)
    session_id = None
    try:
        payload = json.loads(sys.stdin.read(8193))
        session = Session(**payload['session'])
        session_id = session.id
        if not isinstance(session_id, int) or session_id <= 0:
            raise ValueError()
        from .windows_sessions import WindowsSessions
        emit('WORKER_STARTED', session_id=session_id)
        WindowsSessions().native_question(session, payload['requester'], payload.get('instruction'),
                                          trace=lambda event, **fields: emit(event, session_id=session_id, **fields))
        return 0
    except Exception as exc:
        code = getattr(exc, 'code', 'SESSION_NOTICE_FAILED')
        emit('FAILED', session_id=session_id, code=code, winerror=getattr(exc, 'winerror', None))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
