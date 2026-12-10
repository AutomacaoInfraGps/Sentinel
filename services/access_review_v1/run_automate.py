"""Entrada PAD: consome somente uma reserva válida do Sentinel no mesmo Rigel."""
import argparse
import json
import logging
import time
import os
import psutil
from uuid import UUID
from .settings import DATA_ROOT
from .persistence import JobStore
from .runner import run_access_review, cancellation_path
from .session_gate import desktop_lease
from .outcomes import exit_code
from .watchdog import start_watchdog, stop_result


def _windows_session_id():
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    session = wintypes.DWORD()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.ProcessIdToSessionId.restype = wintypes.BOOL
    return session.value if kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)) else None


def execute(execution_id, root=DATA_ROOT):
    store = JobStore(root)
    # Reserva PAD separada do lock do desktop, adquirido pelo runner.
    from filelock import FileLock
    from pathlib import Path
    lock_path = Path(root) / 'runtime' / 'automate-worker.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(lock_path)).acquire(timeout=0):
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (execution_id,)).fetchone()
            if not row:
                raise ValueError('Reserva não encontrada.')
            job = json.loads(row[0])
            state = job.get('meta', {}).get('_automate') or {}
            if (job['status'] != 'running' or state.get('state') != 'dispatched'
                    or time.time() - state.get('at', 0) > 600
                    or cancellation_path(root, execution_id).exists()):
                raise ValueError('Reserva expirada, cancelada ou já consumida.')
            job['meta']['_automate'] = {'state': 'executing', 'at': time.time(),
                                      'session_id': _windows_session_id(),
                                      'process': {'pid': os.getpid(), 'created': psutil.Process().create_time()}}
            db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(job), execution_id))
        def update(percent, message):
            current = store.get(execution_id)
            current.update(percent=percent, message=message, updated_at=time.time())
            store.save(current)
        def event(area, status, message):
            current = store.get(execution_id)
            events = current['meta'].setdefault('events', [])
            events.append({'audit_id': area, 'status': status, 'message': message})
            current['meta']['events'] = events[-1000:]
            store.save(current)
        handler = None
        logger = logging.getLogger('services.access_review_v1')
        previous_level = logger.level
        try:
            log_dir = Path(root) / 'runtime'
            log_dir.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(log_dir / ('automate-' + execution_id + '.log'), encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            start_watchdog(execution_id, root)
            meta = job['meta']
            if meta['audits'] != ['windows'] or meta['mode'] != 'completa':
                raise ValueError('Escopo não permitido ao executor PAD.')
            result = run_access_review(meta['mode'], audit_ids=meta['audits'], root=root,
                                       execution_id=execution_id, attribution=meta['attribution'],
                                       windows_output=meta['windows_output'], progress=update, event=event)
        except Exception as exc:
            from .errors import exception_code, MESSAGES
            import traceback
            from pathlib import Path
            code = exception_code(exc)
            cancelled = cancellation_path(root, execution_id).exists()
            if cancelled:
                code = stop_result(root, execution_id)['code']
            logging.getLogger(__name__).error('execution=%s code=%s exception_type=%s winerror=%s sqlite_name=%s location=%s',
                execution_id, code, type(exc).__name__, getattr(exc, 'winerror', None), getattr(exc, 'sqlite_errorname', None),
                [(Path(frame.filename).name, frame.name, frame.lineno) for frame in traceback.extract_tb(exc.__traceback__)])
            result = {'success': False, 'outcome': 'cancelled' if cancelled else 'failed', 'code': code,
                      'message': f"[{code}] {MESSAGES.get(code, MESSAGES['REVIEW_INTERNAL'])}"}
            if cancelled:
                result = stop_result(root, execution_id)
        finally:
            if handler:
                logger.removeHandler(handler)
                handler.close()
            logger.setLevel(previous_level)
        current = store.get(execution_id)
        current.update(status='completed' if result.get('outcome') in ('success', 'warning') else 'failed',
                       percent=100, result=result, message=result['message'], updated_at=time.time())
        current['meta'].update(outcome=result.get('outcome'), execution_finished_at=time.time())
        store.save(current)
        return exit_code(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execution-id', required=True, type=lambda value: str(UUID(value)))
    args = parser.parse_args()
    try:
        return execute(args.execution_id)
    except Exception as exc:
        print(f'Executor indisponível: {type(exc).__name__}. Confira a reserva e os logs.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
