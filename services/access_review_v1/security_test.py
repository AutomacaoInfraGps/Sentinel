"""Roteiro 3 consolidado: regressões sintéticas e, opcionalmente, WTS sem desconexão."""
import argparse
from datetime import datetime
import getpass
from contextlib import redirect_stdout, redirect_stderr
import json
import os
from pathlib import Path
import time
import unittest
from uuid import uuid4
import psutil
from .errors import exception_code
from .persistence import JobStore
from .rigel_test import verify_package
from .session_gate import SessionGate, desktop_lease
from .session_test import participants, refusal_phase, snapshot
from .settings import PROJECT_ROOT
from .windows_sessions import WindowsSessions

MODULES = ('access_review_automate_sas_test', 'access_review_automate_test',
           'access_review_session_gate_test', 'access_review_session_notice_test',
           'access_review_session_roadmap_test', 'access_review_shared_execution_test',
           'access_review_attribution_test', 'access_review_ad_vault_test', 'access_review_watchdog_test', 'access_review_lifecycle_test')


class NoDisconnect:
    def __init__(self, provider, target):
        self.provider, self.target = provider, target
        self.responses, self.attempts = [], []

    def sessions(self):
        return self.provider.sessions()

    def ask(self, session, requester):
        if session.identity != self.target.identity:
            return False
        response = self.provider.ask_result(session, requester,
            'TESTE SENTINEL — CANCELAMENTO\nClique SIM para iniciar uma espera que será cancelada '
            'automaticamente antes de três minutos. Este teste NÃO desconecta nenhuma sessão.')
        self.responses.append(response)
        return response == 6

    def disconnect(self, session):
        self.attempts.append(session.id)
        raise RuntimeError('Desconexão proibida neste roteiro.')


def cancellation_check(provider, target, account, requester, *, clock=time.monotonic, sleep=time.sleep):
    blocked = NoDisconnect(provider, target)
    gate = SessionGate(blocked, account, requester=requester, clock=clock)
    started = clock()
    armed = False
    try:
        while clock() - started < 105:
            gate.step()
            if blocked.responses and blocked.responses != [6]:
                break
            if blocked.responses == [6] and gate.deadlines:
                armed = True
                break
            sleep(0.5)
        gate.close()
        sessions = provider.sessions()
        return {'yes_received': blocked.responses == [6], 'timer_was_armed': armed,
                'timers_cancelled': not gate.deadlines, 'disconnect_attempts': blocked.attempts,
                'target_still_active': any(s.identity == target.identity and s.active_rdp for s in sessions)}
    finally:
        gate.close()


def run(root, accounts=None, target_account=None, technical_account=None):
    identifier = str(uuid4())
    folder = root / 'resultados-teste' / ('seguranca-' + identifier)
    folder.mkdir(parents=True)
    result = {'started_at': datetime.now().astimezone().isoformat(), 'success': False,
              'real_http_called': False, 'real_ad_queried': False, 'real_disconnect_allowed': False}
    data = root / 'instance/access_review'
    store = JobStore(data)
    job = {'id': identifier, 'kind': 'revisao_acessos', 'status': 'running', 'created_at': time.time(),
           'meta': {'_external_process': {'pid': os.getpid(), 'created': psutil.Process().create_time()}}}
    store.claim(job)
    try:
        with desktop_lease(data):
            suite = unittest.TestLoader().loadTestsFromNames(['tests.unit.' + name for name in MODULES])
            print('REGRESSÕES SINTÉTICAS: sem avisos, consultas ou desconexões reais. Aguarde a conclusão.', flush=True)
            with (folder / 'Regressoes.log').open('w', encoding='utf-8') as stream, redirect_stdout(stream), redirect_stderr(stream):
                tested = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
            print(f'Regressões: {tested.testsRun} testes; {len(tested.failures)} falhas; {len(tested.errors)} erros.', flush=True)
            result['synthetic_backend'] = {'tests': tested.testsRun, 'failures': len(tested.failures),
                                           'errors': len(tested.errors), 'passed': tested.wasSuccessful()}
            if not tested.wasSuccessful():
                return 1
            if accounts:
                provider = WindowsSessions()
                targets = participants(provider, accounts, technical_account)
                target = next((s for s in targets if s.account.casefold() == target_account.casefold()), None)
                if not target:
                    raise ValueError('Alvo de cancelamento não pertence aos participantes.')
                requester = os.environ.get('USERDOMAIN', '') + '\\' + getpass.getuser()
                result['native_before'] = snapshot(targets)
                print('RECUSA: um escolhe NÃO; outro deixa expirar em 90s. A ordem não importa.', flush=True)
                result['refusal'] = {}
                refusal_phase(provider, targets, requester, evidence=result['refusal'])
                phase = result['refusal']
                if not all(phase[k] for k in ('no_received', 'no_response_expired', 'timeout_not_early', 'sessions_unchanged')):
                    raise ValueError('Recusa/timeout não aprovado.')
                if phase.get('native_api_stalled'):
                    print('ALERTA: API do aviso sem retorno; o executor expirou a pergunta sem autorização. O problema nativo permanece registrado.', flush=True)
                print('CANCELAMENTO: somente o alvo recebe a pergunta; escolher SIM. O timer será cancelado automaticamente.', flush=True)
                result['cancellation'] = cancellation_check(provider, target, technical_account, requester)
                cancel = result['cancellation']
                result['success'] = all(cancel[k] for k in ('yes_received', 'timer_was_armed', 'timers_cancelled', 'target_still_active')) and not cancel['disconnect_attempts']
                result['checks_passed'] = result['success']
                if result['success'] and phase.get('native_api_stalled'):
                    result.update(success=False, outcome='warning', code='SESSION_NOTICE_TIMEOUT')
            else:
                result['native_wts'] = 'NOT_RUN; somente regressões sintéticas.'
                result['success'] = True
    except (Exception, KeyboardInterrupt) as exc:
        result.update(code=exception_code(exc), exception_type=type(exc).__name__, winerror=getattr(exc, 'winerror', None))
    finally:
        result['finished_at'] = datetime.now().astimezone().isoformat()
        (folder / 'Resultado-Seguranca.json').write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
        job.update(status='completed' if result['success'] else 'failed')
        store.save(job)
        print('Relatório:', folder / 'Resultado-Seguranca.json', flush=True)
    return 2 if result.get('outcome') == 'warning' else 0 if result['success'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--participants', nargs=2)
    parser.add_argument('--disconnect-account')
    parser.add_argument('--account', default='GALAXIA\\validacao.regional')
    args = parser.parse_args()
    root = PROJECT_ROOT.resolve()
    if os.name != 'nt' or root != Path('C:/testes').resolve():
        parser.exit(1, 'Roteiro permitido somente no pacote em C:\\testes.\n')
    if args.participants and not args.disconnect_account:
        parser.error('Informe o alvo do teste de cancelamento.')
    try:
        verify_package(root)
        return run(root, args.participants, args.disconnect_account, args.account)
    except Exception as exc:
        print(f'[{exception_code(exc)}] Roteiro indisponível; tipo={type(exc).__name__}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
