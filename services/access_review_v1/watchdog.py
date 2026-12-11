"""Supervisor independente: prazo global, cancelamento cooperativo e encerramento confirmado."""
import argparse
import json
import logging
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

import psutil
from filelock import FileLock, Timeout
from .errors import MESSAGES
from .settings import DATA_ROOT, PROJECT_ROOT, ConfigurationError, load_settings

LOG = logging.getLogger(__name__)
STOP_CODES = {'REVIEW_CANCELLED', 'REVIEW_TIMEOUT', 'AUTOMATE_TIMEOUT', 'MONTHLY_PRIORITY_STOP'}


def stop_result(root, identifier):
    from .runner import cancellation_path
    code = 'REVIEW_CANCELLED'
    try:
        record = json.loads(cancellation_path(root, identifier).read_text(encoding='utf-8'))
        if isinstance(record, dict) and record.get('code') in STOP_CODES:
            code = record['code']
    except (OSError, ValueError):
        pass
    return {'success': False, 'outcome': 'cancelled' if code == 'REVIEW_CANCELLED' else 'interrupted',
            'code': code, 'message': f'[{code}] {MESSAGES[code]}'}


def request_stop(root, identifier, code):
    from .runner import cancellation_path
    if code not in STOP_CODES:
        raise ValueError('Motivo de interrupção inválido.')
    path = cancellation_path(root, identifier)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='utf-8') as stream:
            json.dump({'code': code, 'at': time.time()}, stream)
    except FileExistsError:
        pass  # Preserva a primeira solicitação, inclusive a feita pelo operador.


def terminate_executor(process_record, identifier, *, process_factory=psutil.Process):
    """Nunca encerra o servidor web/RDP: exige PID, nascimento e comando do executor reservado."""
    process = process_factory(process_record['pid'])
    if process.create_time() != process_record['created']:
        return  # PID reutilizado não pertence a esta execução.
    command = process.cmdline()
    executor = ('services.access_review_v1.run_automate' in command or
                ('services.access_review_v1.run_monthly' in command and '--inside-pad' in command))
    if (not executor or '--execution-id' not in command
            or command[command.index('--execution-id') + 1] != identifier):
        raise ValueError('Identidade do executor divergente.')
    children = [(child, child.create_time()) for child in process.children(recursive=True)]
    if process.create_time() != process_record['created']:
        return
    # Psutil conserva a identidade do processo ao sinalizar; cada descendente é revalidado.
    for child, created in reversed(children):
        try:
            if child.create_time() == created:
                child.kill()
        except psutil.NoSuchProcess:
            pass
    process.kill()


class Watchdog:
    def __init__(self, root, identifier, *, now=time.time, terminate=terminate_executor):
        from .persistence import JobStore
        self.root, self.identifier = Path(root), str(UUID(identifier))
        self.store = JobStore(root)
        self.now, self.terminate = now, terminate
        try:
            config = load_settings(root)
        except ConfigurationError:
            config = {}
        self.limit = config.get('automate_execution_timeout_seconds', 3600)
        self.grace = config.get('automate_stop_grace_seconds', 60)
        self.path = self.root / 'runtime' / ('watchdog-' + self.identifier + '.json')
        try:
            self.record = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.record = {}

    def record_state(self, **fields):
        self.record.update(fields, at=self.now())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.record), encoding='utf-8')
        temporary.replace(self.path)

    def tick(self):
        from .runner import cancellation_path
        current = self.store.refresh(self.identifier)
        if not current or current['status'] not in ('running', 'queued'):
            return False
        state = current.get('meta', {}).get('_automate') or {}
        code = None
        manual_cutoff = current.get('meta', {}).get('manual_stop_before')
        if manual_cutoff and self.now() >= manual_cutoff:
            code = 'MONTHLY_PRIORITY_STOP'
        elif self.now() - current['created_at'] >= self.limit:
            code = 'REVIEW_TIMEOUT'
        elif state.get('state') == 'dispatched' and self.now() - state.get('at', self.now()) >= 600:
            code = 'AUTOMATE_TIMEOUT'
        if code:
            request_stop(self.root, self.identifier, code)
        if not cancellation_path(self.root, self.identifier).exists():
            return True
        result = stop_result(self.root, self.identifier)
        # Consumo PAD e término antes do início são decididos sob a mesma transação.
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (self.identifier,)).fetchone()
            latest = json.loads(row[0]) if row else None
            if not latest or latest['status'] not in ('running', 'queued'):
                return False
            state = latest.get('meta', {}).get('_automate') or {}
            if state.get('state') != 'executing':
                latest.update(status='failed', result=result, message=result['message'], updated_at=self.now())
                latest['meta'].update(outcome=result['outcome'], execution_finished_at=self.now())
                db.execute("UPDATE jobs SET state='failed',payload=? WHERE id=?", (json.dumps(latest), self.identifier))
                self.record_state(stage='STOPPED_BEFORE_EXECUTOR', code=result['code'])
                return False
        requested = self.record.get('stop_requested_at')
        if requested is None:
            self.record_state(stage='STOP_REQUESTED', stop_requested_at=self.now(), code=result['code'])
            LOG.warning('execution=%s code=%s stage=cooperative_stop', self.identifier, result['code'])
            return True
        if self.now() - requested < self.grace:
            return True
        try:
            process = state.get('process')
            if not process:
                raise ValueError('Executor não identificado.')
            self.terminate(process, self.identifier)
            self.record_state(stage='TERMINATION_REQUESTED', code=result['code'])
            LOG.warning('execution=%s code=%s stage=termination_requested', self.identifier, result['code'])
        except psutil.NoSuchProcess:
            pass
        except (psutil.Error, OSError, ValueError, IndexError) as exc:
            self.record_state(stage='INTERVENTION_REQUIRED', code='WATCHDOG_INTERVENTION_REQUIRED',
                              exception_type=type(exc).__name__, winerror=getattr(exc, 'winerror', None))
            # Mantém a reserva: falha de permissão nunca comprova encerramento.
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT payload FROM jobs WHERE id=?', (self.identifier,)).fetchone()
                job = json.loads(row[0]) if row else None
                if job and job['status'] == 'running':
                    job['message'] = '[WATCHDOG_INTERVENTION_REQUIRED] ' + MESSAGES['WATCHDOG_INTERVENTION_REQUIRED']
                    db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(job), self.identifier))
        # A próxima verificação confirma a morte; sinalizar kill não libera a reserva.
        return True


def start_watchdog(identifier, root=DATA_ROOT):
    identifier = str(UUID(identifier))
    if Path(root).resolve() != DATA_ROOT.resolve():
        raise ValueError('Supervisor exige a instância local do executor.')
    from .windows_sessions import SessionError
    ready = Path(root) / 'runtime' / ('watchdog-' + identifier + '.ready.json')
    def available():
        try:
            record = json.loads(ready.read_text(encoding='utf-8'))
            if time.time() - record['at'] > 30:
                return False
            try:
                return psutil.Process(record['pid']).create_time() == record['created']
            except psutil.AccessDenied:
                # Outra conta Windows pode não consultar o PID; lock vivo e heartbeat recente
                # comprovam o supervisor sem exigir acesso ao processo do administrador.
                try:
                    with FileLock(str(Path(root) / 'runtime' / ('watchdog-' + identifier + '.lock'))).acquire(timeout=0):
                        return False
                except Timeout:
                    return True
        except (OSError, ValueError, KeyError, psutil.Error):
            return False
    if available():
        return
    child = subprocess.Popen([sys.executable, '-B', '-m', 'services.access_review_v1.watchdog', '--execution-id', identifier],
        cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if available():
            return
        if child.poll() is not None and child.returncode != 0:
            break
        time.sleep(.1)
    if child.poll() is None:
        child.kill()
        child.wait(timeout=2)
    raise SessionError('WATCHDOG_UNAVAILABLE')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execution-id', required=True, type=lambda value: str(UUID(value)))
    args = parser.parse_args()
    folder = DATA_ROOT / 'runtime'
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(folder / ('watchdog-' + args.execution_id + '.lock'))).acquire(timeout=0):
            logging.basicConfig(filename=folder / ('watchdog-' + args.execution_id + '.log'), encoding='utf-8',
                                level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
            supervisor = Watchdog(DATA_ROOT, args.execution_id)
            import os
            ready = folder / ('watchdog-' + args.execution_id + '.ready.json')
            identity = {'pid': os.getpid(), 'created': psutil.Process().create_time()}
            ready.write_text(json.dumps({**identity, 'at':time.time()}), encoding='utf-8')
            while True:
                try:
                    if not supervisor.tick():
                        break
                    ready.write_text(json.dumps({**identity, 'at':time.time()}), encoding='utf-8')
                except Exception as exc:
                    LOG.error('execution=%s code=WATCHDOG_INTERVENTION_REQUIRED exception_type=%s winerror=%s',
                              args.execution_id, type(exc).__name__, getattr(exc, 'winerror', None))
                time.sleep(2)
    except Timeout:
        return 0  # Outro supervisor já protege a mesma execução.
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
