"""Contagens em memoria de projecoes reais; nunca persiste identidades."""

from copy import deepcopy
from datetime import datetime, timezone
from threading import Lock

from flask import has_request_context, request


SOURCES = ('postgresql', 'cache_local', 'cadastro')
SURFACES = ('mapa', 'regionais', 'detalhe_regional', 'servidores', 'notificacoes', 'fluxo_neural')
ENDPOINTS = {
    'api_mapa_dados': 'mapa',
    'listar_regionais': 'regionais',
    'detalhar_regional': 'detalhe_regional',
    'servidores': 'servidores',
    'api_inventario_servidores': 'servidores',
    'api_notifications': 'notificacoes',
    'api_fluxo_neural_dados': 'fluxo_neural',
    'api_fluxo_neural_exportar_xlsx': 'fluxo_neural',
}
_lock = Lock()
_started = datetime.now(timezone.utc).isoformat()
_counts = {}


def record(source, *, surface=None, status_preserved=False):
    # Diagnostico opcional: uma falha aqui nunca altera a projecao operacional.
    try:
        if not has_request_context() or source not in SOURCES:
            return
        route_surface = ENDPOINTS.get(request.endpoint)
        if route_surface is None:
            return
        surface = surface if surface in SURFACES else route_surface
        now = datetime.now(timezone.utc).isoformat()
        with _lock:
            item = _counts.setdefault(surface, {
                'fontes': {name: 0 for name in SOURCES},
                'ultima_projecao_em_utc': None, 'ultima_postgresql_em_utc': None,
                'status_protegido_preservado': 0,
            })
            item['fontes'][source] += 1
            item['ultima_projecao_em_utc'] = now
            if source == 'postgresql':
                item['ultima_postgresql_em_utc'] = now
            item['status_protegido_preservado'] += int(bool(status_preserved))
    except Exception:
        return


def snapshot():
    with _lock:
        return {
            'desde_inicio_processo_em_utc': _started,
            'contagens_sao_projecoes_nao_servidores_unicos': True,
            'auditoria_visual_realizada': False,
            'por_superficie': deepcopy(_counts),
        }
