"""Use the existing bulk collector/publication once for a primary SQL checklist."""

from copy import deepcopy

from services import switch_observation_storage as storage
from services.switch_observation_repository import SwitchObservationError


def collect_results(manager):
    if not storage.enabled():
        return manager.verificar_todos_switches()
    # Same full-inventory path used by the web refresh. Per-switch verification
    # rewrites the aggregate repeatedly and races other active SQL writers.
    if not manager._carregar_switches_api():
        raise SwitchObservationError()
    manager._carregar_switches_sql()
    results = {}
    for record in manager.switches:
        name = record.get('host')
        if not isinstance(name, str) or not name or name in results:
            raise SwitchObservationError('conflito')
        results[name] = deepcopy(record)
    if not results:
        raise SwitchObservationError('dados_invalidos')
    return results
