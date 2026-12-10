"""Calendário mensal e prioridade de admissão compartilhados por CLI, PAD e web."""
from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

ZONE = ZoneInfo('America/Sao_Paulo')
DAY, HOUR = 5, 6
MANUAL_LEAD_MINUTES = 90
START_TOLERANCE_MINUTES = 30


def occurrence(year, month):
    return datetime(year, month, DAY, HOUR, tzinfo=ZONE)


def next_occurrence(timestamp):
    current = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(ZONE)
    due = occurrence(current.year, current.month)
    if current >= due:
        year, month = (current.year + 1, 1) if current.month == 12 else (current.year, current.month + 1)
        due = occurrence(year, month)
    return due


def manual_policy(db, timestamp):
    current = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(ZONE)
    due = occurrence(current.year, current.month)
    starts, expires = due - timedelta(minutes=MANUAL_LEAD_MINUTES), due + timedelta(minutes=START_TOLERANCE_MINUTES)
    blocked = starts <= current < expires
    observed = False
    if current.day == DAY and current >= due:
        # Somente a entrada mensal confiável grava scheduled_for. JSON do navegador não o recebe.
        for (payload,) in db.execute('SELECT payload FROM jobs'):
            job = json.loads(payload)
            meta = job.get('meta') or {}
            if (meta.get('attribution') or {}).get('trigger') == 'monthly' and meta.get('scheduled_for') == due.isoformat():
                observed = True
                if job['status'] in ('completed','failed'):
                    blocked = False
                    break
    warning = current.day == DAY and current >= expires and not observed
    return {'blocked': blocked, 'scheduled_for': due.isoformat(), 'starts_at': starts.isoformat(),
            'until': expires.isoformat(), 'warning':'MONTHLY_NOT_STARTED' if warning else None,
            'message': ('Execuções manuais indisponíveis: revisão mensal programada para as 06h (Brasília). '
                        'A prioridade começa às 04h30 e permanece durante a execução mensal.') if blocked else
                       'A revisão mensal não confirmou início até 06h30. Pedidos manuais liberados; confira o agendamento.' if warning else ''}


def prepare_admission(db, job, timestamp, root):
    from .errors import MonthlyPriorityError
    attribution = job.get('meta', {}).get('attribution') or {}
    # Entradas antigas sem autoria também não podem contornar a janela de prioridade.
    if attribution.get('trigger') != 'monthly' and manual_policy(db, timestamp)['blocked']:
        raise MonthlyPriorityError()
    if attribution.get('trigger') == 'manual':
        # Deixa tempo para a tolerância de parada e confirmação antes da mensal.
        from .settings import load_settings, ConfigurationError
        try:
            grace = load_settings(root)['automate_stop_grace_seconds']
        except ConfigurationError:
            grace = 60
        job.setdefault('meta', {})['manual_stop_before'] = next_occurrence(timestamp).timestamp() - grace - 60
