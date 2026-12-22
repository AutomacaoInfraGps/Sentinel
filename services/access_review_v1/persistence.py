"""Estado duravel dos jobs e eventos sanitizados da Revisao de Acessos."""
import json
from pathlib import Path
import sqlite3
import time
from queue import Full
from contextlib import contextmanager
from .errors import ReviewBusyError
from .settings import DATA_ROOT


def public_job(job):
    """Nunca publica credenciais, identidade técnica ou metadados internos."""
    from .attribution import attribution_author
    if not job:
        return None
    result = {key: job.get(key) for key in ('id', 'kind', 'status', 'percent', 'message', 'detail', 'created_at', 'updated_at')}
    meta = job.get('meta') or {}
    result['meta'] = {key: meta.get(key) for key in ('execution_started_at', 'execution_finished_at', 'audits', 'windows_output', 'mode', 'event_count', 'outcome', 'session_stage')}
    result['meta']['events'] = meta.get('events') or []
    try:
        result['meta']['requested_by'] = attribution_author(meta.get('attribution'))
    except ValueError:
        result['meta']['requested_by'] = 'Não registrado'
    result['meta']['trigger'] = (meta.get('attribution') or {}).get('trigger')
    result['meta']['windows_servers'] = meta.get('windows_servers')
    return result


class JobStore:
    def __init__(self, root=DATA_ROOT):
        self.path = Path(root) / 'queue.sqlite3'

    @contextmanager
    def admission(self):
        from filelock import FileLock, Timeout
        from .errors import MaintenanceBusyError
        path = self.path.parent / 'runtime/admission.lock'
        path.parent.mkdir(parents=True,exist_ok=True)
        try:
            with FileLock(str(path)).acquire(timeout=0):
                yield
        except Timeout:
            raise MaintenanceBusyError() from None

    @contextmanager
    def connect(self):
        from services import access_review_history_storage as storage
        if storage.enabled(self.path.parent):
            session = storage.connect(self.path.parent)
            try:
                with session:
                    yield session
            finally:
                session.close()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, created REAL NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL)')
        try:
            with db:
                yield db
        finally:
            db.close()

    def save(self, job):
        with self.connect() as db:
            db.execute('INSERT INTO jobs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,payload=excluded.payload',
                       (job['id'], job['created_at'], job['status'], json.dumps(job, ensure_ascii=False)))
            # A manutenção remove manuais junto dos arquivos. Mensais não expiram.

    def append_event(self, job_id, audit_id, status, message, *, session_stage=None):
        """Append against the latest payload; never overwrite a PAD claim with backend cache."""
        from datetime import datetime, timezone
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                return
            job = json.loads(row[0])
            meta = job.setdefault('meta', {})
            if session_stage is not None:
                meta['session_stage'] = session_stage
                job.update(percent=1, message=message)
            events = meta.setdefault('events', [])
            meta['event_count'] = max(meta.get('event_count', 0), len(events)) + 1
            events.append(dict(audit_id=audit_id, status=status, message=message[:800],
                               occurred_at=datetime.now(timezone.utc).isoformat()))
            meta['events'] = events[-1000:]
            job['updated_at'] = time.time()
            db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(job, ensure_ascii=False), job_id))

    def get(self, job_id):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                from uuid import UUID
                try:
                    identity = UUID(str(job_id))
                    row = db.execute('SELECT payload FROM jobs WHERE id IN (?,?)',(str(identity),identity.hex)).fetchone()
                except ValueError:
                    pass
        return json.loads(row[0]) if row else None

    def next_pending(self):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM jobs WHERE state='queued' ORDER BY created,rowid LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None

    def pending_count(self):
        with self.connect() as db:
            return db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]

    def enqueue(self, job, limit=100, exclusive=False):
        """Conta e insere sob o mesmo lock SQLite, inclusive entre processos."""
        with self.admission(), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire_external(db)
            from .schedule import prepare_admission
            prepare_admission(db, job, time.time(), self.path.parent)
            if exclusive and db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1").fetchone():
                raise ReviewBusyError()
            count = db.execute("SELECT count(*) FROM jobs WHERE state='queued'").fetchone()[0]
            if count >= limit:
                raise Full()
            db.execute('INSERT INTO jobs VALUES (?,?,?,?)',
                       (job['id'], job['created_at'], 'queued', json.dumps(job, ensure_ascii=False)))
            return count + 1

    def _expire_external(self, db):
        """Só libera execuções externas quando a morte do processo foi confirmada."""
        import psutil
        for job_id, payload in db.execute("SELECT id,payload FROM jobs WHERE state='running'").fetchall():
            job = json.loads(payload)
            automate = job.get('meta', {}).get('_automate')
            if automate:
                process = automate.get('process')
                if not process:
                    continue  # PID do despachante não prova o término do executor PAD.
            else:
                process = job.get('meta', {}).get('_external_process')
            if not process:
                continue
            try:
                alive = psutil.Process(process['pid']).create_time() == process['created']
            except psutil.NoSuchProcess:
                alive = False
            except psutil.AccessDenied:
                continue
            if not alive:
                if automate:
                    from .runner import cancellation_path
                    try:
                        cancelled = cancellation_path(self.path.parent, job_id).exists()
                    except ValueError:
                        cancelled = False
                    code = 'REVIEW_CANCELLED' if cancelled else 'AUTOMATE_EXECUTOR_STOPPED'
                    outcome = 'cancelled' if cancelled else 'interrupted'
                    from .errors import MESSAGES
                    result = {'success': False, 'outcome': outcome, 'code': code,
                              'message': f'[{code}] {MESSAGES[code]}'}
                    if cancelled:
                        from .watchdog import stop_result
                        result = stop_result(self.path.parent, job_id)
                        code, outcome = result['code'], result['outcome']
                    job.update(result=result)
                    job['meta'].update(outcome=outcome, execution_finished_at=time.time())
                    import logging
                    logging.getLogger(__name__).warning('execution=%s code=%s mechanism=confirmed_process_exit', job_id, code)
                    message = result['message']
                else:
                    message = 'Execução interrompida pela parada do executor.'
                job.update(status='failed', message=message, updated_at=time.time())
                db.execute("UPDATE jobs SET state='failed',payload=? WHERE id=?", (json.dumps(job, ensure_ascii=False), job_id))

    def refresh(self, job_id):
        """Reconcilia a execução com o processo real, inclusive sem uma página aberta."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire_external(db)
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def cancel_pending_automate(self, job_id):
        """Cancelamento terminal antes do consumo PAD; um acionamento tardio será rejeitado."""
        from .watchdog import stop_result
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (job_id,)).fetchone()
            if not row:
                return False
            job = json.loads(row[0])
            if job['status'] != 'running' or job.get('meta', {}).get('_automate', {}).get('state') != 'dispatched':
                return False
            result = stop_result(self.path.parent, job_id)
            job.update(status='failed', result=result, message=result['message'], updated_at=time.time())
            job['meta'].update(outcome=result['outcome'], execution_finished_at=time.time())
            db.execute("UPDATE jobs SET state='failed',payload=? WHERE id=?", (json.dumps(job), job_id))
        return True

    def claim(self, job):
        """Reserva atômica comum à entrada mensal, CLI e solicitações web."""
        with self.admission(), self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire_external(db)
            if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running') AND id<>? LIMIT 1", (job['id'],)).fetchone():
                raise ReviewBusyError()
            existing = db.execute('SELECT payload FROM jobs WHERE id=?', (job['id'],)).fetchone()
            if existing:
                return False
            from .schedule import prepare_admission
            prepare_admission(db, job, time.time(), self.path.parent)
            db.execute('INSERT INTO jobs VALUES (?,?,?,?)', (job['id'], job['created_at'], 'running', json.dumps(job, ensure_ascii=False)))
            return True

    def manual_policy(self):
        from .schedule import manual_policy
        with self.connect() as db:
            return manual_policy(db, time.time())

    def active(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._expire_external(db)
            row = db.execute("SELECT payload FROM jobs WHERE state IN ('queued','running') ORDER BY created LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None

    def interrupt_running(self):
        with self.connect() as db:
            rows = db.execute("SELECT payload FROM jobs WHERE state='running'").fetchall()
        for row in rows:
            job = json.loads(row[0])
            if job.get('meta', {}).get('_external_process') or job.get('meta', {}).get('_automate'):
                continue
            job.update(status='failed', message='Execucao interrompida pela parada do Sentinel.',
                       detail='Confira a sessao de captura antes de solicitar uma nova execucao.', updated_at=time.time())
            self.save(job)
