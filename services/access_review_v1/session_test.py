"""Roteiro 2 nativo: participantes explícitos, sem HTTP/AD e sem logoff."""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
import getpass
import json
import os
from pathlib import Path
import time
from uuid import uuid4
import psutil
from .errors import exception_code, MESSAGES
from .outcomes import exit_code
from .persistence import JobStore
from .rigel_test import verify_package
from .session_gate import SessionGate, desktop_lease
from .settings import PROJECT_ROOT
from .windows_sessions import WindowsSessions, NOTICE, SessionError


def snapshot(sessions):
    return [{'id': s.id, 'state': s.state, 'logon': s.logon} for s in sessions]


def participants(provider, accounts, technical_account):
    names = [name.casefold() for name in accounts]
    if len(names) != 2 or len(set(names)) != 2:
        raise SessionError('SESSION_TEST_PARTICIPANTS')
    active = [s for s in provider.sessions() if s.active_rdp]
    if len(active) != 2 or {s.account.casefold() for s in active} != set(names):
        raise SessionError('SESSION_TEST_PARTICIPANTS')
    if any(s.account.casefold() == technical_account.casefold() for s in active):
        raise SessionError('SESSION_TEST_PARTICIPANTS')
    return sorted(active, key=lambda s: names.index(s.account.casefold()))


def refusal_phase(provider, targets, requester, *, clock=time.monotonic, evidence=None):
    """Somente mensagens: mesmo um Sim inesperado não desconecta nesta fase."""
    instruction = ('TESTE SENTINEL — ETAPA 1/2\nUm participante deve clicar NÃO e o outro deve deixar '
                   'o aviso expirar em 90 segundos. A ordem das contas não importa. Nesta etapa não haverá desconexão.')
    started = clock()
    evidence = evidence if evidence is not None else {}
    records = [{'session_id': target.id, 'status': 'PENDING'} for target in targets]
    evidence['deliveries'] = records
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        futures = [pool.submit(provider.ask_result, target, requester, instruction) for target in targets]
        pending = set(futures)
        completed = set()
        while pending:
            done, pending = wait(pending, timeout=0.5)
            failure = None
            for future in done - completed:
                completed.add(future)
                record = records[futures.index(future)]
                try:
                    record.update(status='RETURNED', response=future.result())
                except Exception as exc:
                    record.update(status='FAILED', code=exception_code(exc), exception_type=type(exc).__name__,
                                  winerror=getattr(exc, 'winerror', None), native_events=getattr(exc, 'diagnostics', []))
                    if getattr(exc, 'code', None) == 'SESSION_NOTICE_TIMEOUT' and getattr(exc, 'response_window_elapsed', False):
                        record.update(status='EXPIRED_BY_EXECUTOR', response=None, authorization=False)
                    else:
                        failure = exc
            if failure:
                raise failure
            if clock() - started > 105:
                raise SessionError('SESSION_NOTICE_TIMEOUT')
        responses = [record.get('response') for record in records]
        elapsed = clock() - started
        active = {s.identity for s in provider.sessions() if s.active_rdp}
        evidence.update({'responses': responses, 'elapsed_seconds': round(elapsed, 3),
                'no_received': responses.count(7) == 1,
                'timeout_received': responses.count(32000) == 1,
                'no_response_expired': responses.count(32000) + sum(record['status'] == 'EXPIRED_BY_EXECUTOR' for record in records) == 1,
                'native_timeout_confirmed': responses.count(32000) == 1,
                'native_api_stalled': any(record['status'] == 'EXPIRED_BY_EXECUTOR' for record in records),
                'timeout_not_early': elapsed >= 88,
                'sessions_unchanged': all(s.identity in active for s in targets)})
        return evidence
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


class ConsentingParticipants:
    """Além do gate, aplica whitelist e valida o consentimento imediatamente antes da ação."""
    def __init__(self, provider, targets, clock=time.monotonic, *, disconnect_account):
        self.provider, self.clock = provider, clock
        self.allowed = {s.identity for s in targets}
        selected = [s.identity for s in targets if s.account.casefold() == disconnect_account.casefold()]
        if len(selected) != 1:
            raise SessionError('SESSION_TEST_TARGET')
        self.disconnect_target = selected[0]
        self.responses, self.disconnects = {}, []

    def sessions(self):
        sessions = self.provider.sessions()
        if any(s.active_rdp and s.identity not in self.allowed for s in sessions):
            raise ValueError('Os participantes ativos mudaram; teste interrompido.')
        return sessions

    def ask(self, target, requester):
        if target.identity not in self.allowed:
            return False
        if target.identity == self.disconnect_target:
            instruction = ('TESTE SENTINEL — ETAPA 2/2\nSOMENTE SUA conexão é o alvo desta desconexão.\n'
                           + NOTICE + '\nClique SIM para autorizar. Não haverá logoff.')
        else:
            instruction = ('TESTE SENTINEL — ETAPA 2/2\nSUA conexão NÃO será desconectada. '
                           'Você participa apenas como observador. Clique SIM para confirmar o recebimento do aviso; '
                           'isso não autoriza desconectar sua sessão.')
        response = self.provider.ask_result(target, requester, instruction)
        self.responses[target.identity] = {'response': response, 'at': self.clock()}
        return response == 6 and target.identity == self.disconnect_target

    def disconnect(self, target):
        consent = self.responses.get(target.identity)
        if (self.disconnects or target.identity != self.disconnect_target or not consent
                or consent['response'] != 6 or self.clock() - consent['at'] < 180):
            raise ValueError('Desconexão recusada: consentimento, prazo ou limite inválido.')
        if self.provider.disconnect(target):
            self.disconnects.append({'id': target.id, 'logon': target.logon,
                                     'seconds_after_yes': round(self.clock() - consent['at'], 3)})
            return True
        return False


def consent_phase(provider, targets, account, requester, *, disconnect_account, clock=time.monotonic, sleep=time.sleep):
    restricted = ConsentingParticipants(provider, targets, clock, disconnect_account=disconnect_account)
    gate = SessionGate(restricted, account, requester=requester, clock=clock)
    started, last = clock(), None
    try:
        while clock() - started <= 285:
            state = gate.step()
            if state != last:
                print(state, flush=True)
                last = state
            if state == 'SESSION_READY':
                break
            sleep(0.5)
        sessions = provider.sessions()
        return {'both_accepted': len(restricted.responses) == 2 and all(r['response'] == 6 for r in restricted.responses.values()),
                'target_session_id': restricted.disconnect_target[0],
                'only_selected_target_disconnected': bool(restricted.disconnects) and all(r['id'] == restricted.disconnect_target[0] for r in restricted.disconnects),
                'disconnects': restricted.disconnects,
                'one_disconnect_only': len(restricted.disconnects) == 1,
                'minimum_delay_respected': bool(restricted.disconnects) and all(r['seconds_after_yes'] >= 180 for r in restricted.disconnects),
                'slot_released': sum(s.active_rdp for s in sessions) < 2,
                'original_sessions_still_exist': all(s.identity in {current.identity for current in sessions} for s in targets),
                'sessions_after': snapshot([s for s in sessions if s.identity in restricted.allowed])}
    finally:
        gate.close()


def run(root, accounts, account, *, phase='all', disconnect_account):
    data = root / 'instance/access_review'
    provider = WindowsSessions()
    targets = participants(provider, accounts, account)
    selected = [s for s in targets if s.account.casefold() == disconnect_account.casefold()]
    if len(selected) != 1:
        raise SessionError('SESSION_TEST_TARGET')
    identifier = str(uuid4())
    folder = root / 'resultados-teste' / ('sessoes-' + identifier)
    requester = os.environ.get('USERDOMAIN', '') + '\\' + getpass.getuser()
    store = JobStore(data)
    job = {'id': identifier, 'kind': 'revisao_acessos', 'status': 'running', 'created_at': time.time(),
           'meta': {'_external_process': {'pid': os.getpid(), 'created': psutil.Process().create_time()},
                    'attribution': {'trigger': 'manual', 'requester': requester}, 'mode': 'teste_sessoes', 'audits': []}}
    store.claim(job)
    result = {'started_at': datetime.now().astimezone().isoformat(), 'sessions_before': snapshot(targets),
              'http_called': False, 'ad_queried': False, 'logoff_called': False, 'success': False,
              'phase': phase, 'disconnect_target_id': selected[0].id}
    try:
        folder.mkdir(parents=True)
        with desktop_lease(data):
            if phase == 'all':
                print('ETAPA 1: um participante escolhe NÃO; o outro deixa expirar. A ordem não importa.', flush=True)
                result['refusal'] = {}
                refusal_phase(provider, targets, requester, evidence=result['refusal'])
                first = result['refusal']
                if not all(first[key] for key in ('no_received', 'no_response_expired', 'timeout_not_early', 'sessions_unchanged')):
                    raise ValueError('Etapa 1 não aprovada; a etapa de desconexão não será iniciada.')
            else:
                result['refusal'] = {'status': 'NOT_RUN', 'reason': 'Execução isolada da etapa 2.'}
            print(f'ETAPA 2: somente a sessão {selected[0].id} pode ser desconectada após SIM e três minutos. A outra é observadora.', flush=True)
            result['consent'] = consent_phase(provider, targets, account, requester, disconnect_account=disconnect_account)
            final = result['consent']
            result['success'] = all(final[key] for key in ('both_accepted', 'one_disconnect_only', 'minimum_delay_respected', 'slot_released', 'original_sessions_still_exist', 'only_selected_target_disconnected'))
    except (Exception, KeyboardInterrupt) as exc:
        result.update(code=exception_code(exc), exception_type=type(exc).__name__, winerror=getattr(exc, 'winerror', None))
    finally:
        folder.mkdir(parents=True, exist_ok=True)
        result['finished_at'] = datetime.now().astimezone().isoformat()
        (folder / 'Resultado-Sessoes.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        job.update(status='completed' if result['success'] else 'failed', message='Roteiro de sessões finalizado.', updated_at=time.time())
        store.save(job)
        print('Resultado:', folder / 'Resultado-Sessoes.json', flush=True)
    return 0 if result['success'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--participants', nargs=2, required=True)
    parser.add_argument('--account', required=True)
    parser.add_argument('--disconnect-account', required=True)
    parser.add_argument('--phase', choices=('all', 'consent'), default='all')
    args = parser.parse_args()
    root = PROJECT_ROOT.resolve()
    if os.name != 'nt' or root != Path('C:/testes').resolve():
        parser.exit(1, 'Roteiro permitido somente em C:\\testes.\n')
    try:
        verify_package(root)
        return run(root, args.participants, args.account, phase=args.phase, disconnect_account=args.disconnect_account)
    except Exception as exc:
        code = exception_code(exc)
        print(f'[{code}] {MESSAGES.get(code, MESSAGES["REVIEW_INTERNAL"])} Tipo={type(exc).__name__}; winerror={getattr(exc, "winerror", None)}')
        return exit_code({'success': False, 'code': exception_code(exc)})


if __name__ == '__main__':
    raise SystemExit(main())
