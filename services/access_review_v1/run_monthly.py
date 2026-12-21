"""Entrada local para o agendador autorizado; nao oferece autoria mensal pela API web."""
import argparse
from .attribution import monthly_attribution
from .runner import run_access_review, AccessReviewRunnerError
from .errors import ReviewBusyError
from .outcomes import exit_code
from .settings import load_settings, ConfigurationError


def monthly_audits(root):
    """O escopo mensal vem da configuração local, nunca do corpo HTTP."""
    return list(dict.fromkeys(load_settings(root)['areas']))


def execute_inside_pad(execution_id, *, root=None, windows_output='ambos'):
    """Entrada de recorrência autorizada: reserva mensal antes da coleta, sem URL SAS."""
    from .settings import DATA_ROOT
    from .persistence import JobStore
    from .run_automate import execute
    from .schedule import occurrence, ZONE
    from datetime import datetime
    from uuid import UUID
    import time
    root = DATA_ROOT if root is None else root
    audits = monthly_audits(root)
    identifier = str(UUID(str(execution_id)))
    now = time.time()
    local = datetime.fromtimestamp(now, ZONE)
    job = {'id':identifier, 'kind':'revisao_acessos', 'status':'running', 'created_at':now,
           'updated_at':now, 'percent':1, 'message':'Preparando a revisão mensal.',
           'meta':{'mode':'completa', 'audits':audits, 'windows_output':windows_output if 'windows' in audits else 'ambos',
                   'attribution':monthly_attribution(), 'events':[], 'execution_started_at':now,
                   'scheduled_for':occurrence(local.year, local.month).isoformat(),
                   '_automate':{'state':'dispatched','at':now}}}
    store = JobStore(root)
    from .maintenance import run as maintain
    maintain(root)
    if not store.claim(job):
        raise ReviewBusyError()  # Repetição do mesmo pedido não consome outra vez.
    try:
        result = execute(identifier, root)
        current = store.get(identifier) or {}
        if result in (0, 2) and current.get('meta', {}).get('outcome') in ('success', 'warning'):
            from .sharepoint_publication import queue_if_enabled
            queue_if_enabled(identifier, root)
        return result
    finally:
        maintain(root)


def main():
    parser = argparse.ArgumentParser(description='Executar a revisão mensal com autoria Sentinel.')
    parser.add_argument('--windows-output', choices=('evidencias', 'xlsx', 'ambos'), default='ambos')
    parser.add_argument('--via-automate', action='store_true', help='Reservar e acionar a coleta pelo fluxo de nuvem configurado.')
    parser.add_argument('--inside-pad', action='store_true', help='Recorrência cloud já abriu a sessão; reservar e executar localmente, sem URL.')
    parser.add_argument('--execution-id')
    args = parser.parse_args()
    try:
        if args.inside_pad:
            if args.via_automate or not args.execution_id:
                parser.error('--inside-pad exige --execution-id e não aceita --via-automate.')
            return execute_inside_pad(args.execution_id, windows_output=args.windows_output)
        if args.execution_id:
            parser.error('--execution-id é exclusivo de --inside-pad.')
        if args.via_automate:
            from .automate import dispatch, configuration
            from .persistence import JobStore
            from .settings import DATA_ROOT
            from .runner import cancellation_path
            from uuid import uuid4
            import time
            import os
            import psutil
            configuration()
            audits = monthly_audits(DATA_ROOT)
            job_id = str(uuid4())
            store = JobStore(DATA_ROOT)
            now = time.time()
            job = {'id': job_id, 'kind': 'revisao_acessos', 'status': 'running', 'created_at': now,
                   'updated_at': now, 'percent': 1, 'message': 'Preparando a revisão mensal.',
                   'meta': {'mode': 'completa', 'audits': audits, 'windows_output': args.windows_output if 'windows' in audits else 'ambos',
                            'attribution': monthly_attribution(), 'events': [], 'execution_started_at': now,
                            '_external_process': {'pid': os.getpid(), 'created': psutil.Process().create_time()}}}
            from datetime import datetime
            from .schedule import occurrence, ZONE
            local = datetime.fromtimestamp(now, ZONE)
            job['meta']['scheduled_for'] = occurrence(local.year, local.month).isoformat()
            store.claim(job)
            def progress(percent, message):
                current = store.get(job_id)
                current.update(percent=percent, message=message, updated_at=time.time())
                store.save(current)
            try:
                result = dispatch(job_id, DATA_ROOT, progress, lambda: cancellation_path(DATA_ROOT, job_id).exists())
            except Exception:
                current = store.get(job_id)
                current.update(status='failed', message='Não foi possível iniciar a revisão mensal.', updated_at=time.time())
                store.save(current)
                raise
            print(result['message'])
            return exit_code(result)
        from .settings import DATA_ROOT
        audits = monthly_audits(DATA_ROOT)
        result = run_access_review('completa', audit_ids=audits, windows_output=args.windows_output if 'windows' in audits else 'ambos',
                                   attribution=monthly_attribution())
    except ReviewBusyError as exc:
        parser.exit(3, f'[{exc.code}] {exc}\n')
    except (AccessReviewRunnerError, ConfigurationError, OSError) as exc:
        if getattr(exc, 'code', None) == 'DESKTOP_BUSY':
            parser.exit(3, f'[{exc.code}] {exc}\n')
        parser.exit(1, 'Execução mensal indisponível. Confira a configuração das revisões e do executor.\n')
    print(result['message'])
    return exit_code(result)


if __name__ == '__main__':
    raise SystemExit(main())
