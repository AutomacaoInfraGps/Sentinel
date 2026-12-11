"""Consentimento por execução; espera por mudança de disponibilidade, sem relançar fluxos."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import logging
import time
from filelock import FileLock, Timeout
from .windows_sessions import SessionError

LOG = logging.getLogger(__name__)


@contextmanager
def desktop_lease(root):
    """Contrato cooperativo para TODOS os processos Sentinel que usam este desktop."""
    path = Path(root) / 'runtime' / 'desktop.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(path))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        raise SessionError('DESKTOP_BUSY') from None
    try:
        yield
    finally:
        lock.release()


class SessionGate:
    def __init__(self, provider, account, limit=2, reuse=True, clock=time.monotonic, requester='Sentinel', request_consent=True):
        self.provider, self.account = provider, account.casefold()
        self.requester = requester
        self.request_consent = request_consent
        self.limit, self.reuse, self.clock = limit, reuse, clock
        self.asked, self.pending, self.deadlines = set(), {}, {}
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='sentinel-consentimento')

    def close(self):
        self.deadlines.clear()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def step(self):
        sessions = self.provider.sessions()  # Falha de consulta nunca significa vaga livre.
        current = {s.identity: s for s in sessions}
        for identity, future in list(self.pending.items()):
            if future.done():
                del self.pending[identity]
                allowed = future.result()
                LOG.info('code=SESSION_CONSENT session_id=%s accepted=%s', identity[0], allowed)
                if allowed and identity in current and current[identity].active_rdp:
                    self.deadlines[identity] = self.clock() + 180
        own = [s for s in sessions if s.account.casefold() == self.account]
        active = [s for s in sessions if s.active_rdp]
        if len(own) > 1:
            return 'SESSION_REUSE_CONFLICT'
        # Uma sessão própria ativa não é presumida residual ou ociosa.
        if any(s.state != 4 for s in own):
            return 'SERVICE_SESSION_ACTIVE'
        available = len(active) < self.limit
        if available:
            # Uma vaga já foi liberada: nenhum consentimento restante será consumido.
            self.deadlines.clear()
            if own and not self.reuse:
                return 'SESSION_REUSE_CONFLICT'
            return 'SESSION_READY'
        for identity, deadline in list(self.deadlines.items()):
            if identity not in current or not current[identity].active_rdp:
                del self.deadlines[identity]
                continue
            if self.clock() >= deadline:
                # Reconsulta identidade + capacidade antes de cada ação.
                refreshed = self.provider.sessions()
                if sum(s.active_rdp for s in refreshed) < self.limit:
                    self.deadlines.clear()
                    return 'SESSION_READY'
                target = next((s for s in refreshed if s.identity == identity and s.active_rdp), None)
                if target:
                    self.provider.disconnect(target)
                del self.deadlines[identity]
                return 'SESSION_WAITING'  # Confirma a liberação na próxima consulta.
        for session in active:
            if self.request_consent and session.account.casefold() != self.account and session.identity not in self.asked:
                self.asked.add(session.identity)
                self.pending[session.identity] = self.pool.submit(self.provider.ask, session, self.requester)
        return 'SESSION_DISCONNECT_PENDING' if self.deadlines else 'SESSION_WAITING'
