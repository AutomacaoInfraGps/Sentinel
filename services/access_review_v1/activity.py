"""Operational milestones and bounded waiting notices; never infer a deadlock."""
import logging
import time

STEPS = {
    'AD_DOMAIN': 'consultando domínio e controlador',
    'AD_SCHEMA': 'resolvendo o catálogo de atributos e permissões',
    'AD_GROUPS': 'inventariando grupos do domínio',
    'AD_USERS_STATE': 'consultando o estado dos usuários do AD',
    'AD_USERS_EXPORT': 'consultando usuários para o XLSX',
    'AD_SERVERS': 'inventariando servidores do domínio',
    'AD_STANDARD_GROUP': 'consultando grupo administrativo',
    'AD_REGIONAL_DISCOVERY': 'descobrindo regionais e delegações gerais',
    'AD_REGIONAL': 'consultando permissões e membros da regional',
    'AD_GPO': 'consultando a cobertura da GPO dos servidores',
    'AD_LOCAL_SERVER': 'consultando usuários locais e Administradores via WinRM',
    'AD_CAPTURE_PLAN': 'calculando o plano de capturas',
    'AD_DESKTOP': 'preparando e validando o desktop para capturas',
    'AD_CAPTURE': 'capturando evidência do AD/servidor',
    'AD_CAPTURE_PROGRESS': 'capturas de tela salvas',
    'AD_SAVE': 'salvando o resultado da coleta',
}


class CollectionActivity:
    """Liveness notices do not reset collection/watchdog deadlines or advance %."""
    def __init__(self, emit, *, clock=time.monotonic, interval=60, stale_after=180):
        self.emit, self.clock = emit, clock
        self.interval, self.stale_after = interval, stale_after
        self.started = self.last_event = self.last_notice = clock()
        self.step_started = self.started
        self.step = 'inicialização do coletor'
        self.waiting = False

    def observe(self, code, message, status):
        now = self.clock()
        if self.waiting:
            self.emit('running', '[COLLECTOR_ACTIVITY_RESUMED] O coletor voltou a publicar etapas.')
        self.waiting = False
        self.last_event = self.last_notice = now
        if status == 'running':
            self.step, self.step_started = message, now
        logging.getLogger(__name__).info(
            'code=%s status=%s elapsed_seconds=%d step_seconds=%d step=%s',
            code, status, int(now-self.started), int(now-self.step_started), message)

    def tick(self):
        now = self.clock()
        if now - self.last_notice < self.interval:
            return
        self.last_notice = now
        silent = int(now-self.last_event)
        self.waiting = silent >= self.stale_after
        code = 'COLLECTOR_WAITING' if self.waiting else 'COLLECTOR_PROCESS_RUNNING'
        message = (
            f'[{code}] Processo ainda em execução; etapa: {self.step}. '
            f'Tempo total: {int(now-self.started)}s; sem novo marco há {silent}s. '
            + ('Espera prolongada; isso não confirma travamento. ' if self.waiting else '')
            + 'O limite de tempo e o cancelamento continuam ativos.'
        )
        logging.getLogger(__name__).log(logging.WARNING if self.waiting else logging.INFO, message)
        self.emit('warning' if self.waiting else 'running', message)
