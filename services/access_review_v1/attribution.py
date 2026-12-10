"""Autoria definida pelo servidor, separada da identidade tecnica do executor."""
import re


def validate_attribution(value):
    if not isinstance(value, dict) or set(value) != {'trigger', 'requester'}:
        raise ValueError('Contexto de autoria invalido.')
    trigger, requester = value['trigger'], value['requester']
    if trigger == 'monthly' and requester is None:
        return {'trigger': trigger, 'requester': None}
    if trigger == 'manual' and isinstance(requester, str):
        requester = requester.strip()
        if 0 < len(requester) <= 160 and not re.search(r'[\x00-\x1f\x7f]', requester):
            return {'trigger': trigger, 'requester': requester}
    raise ValueError('Solicitante ou origem da execucao invalidos.')


def manual_attribution(requester):
    return validate_attribution({'trigger': 'manual', 'requester': requester})


def monthly_attribution():
    return {'trigger': 'monthly', 'requester': None}


def attribution_author(value):
    context = validate_attribution(value)
    return context['requester'] if context['trigger'] == 'manual' else 'Sentinel'
