"""Condições independentes do painel Fortinet, sem consultas externas."""


def device_state(device):
    """Estado do permissionamento; disponibilidade de rede é independente."""
    if (device.get('consulta_indisponivel') or device.get('sem_permissao')
            or device.get('consulta_valida') is False):
        return 'indisponivel'
    if device.get('novos') or device.get('removidos'):
        return 'alerta'
    return 'ok'


def classify_snapshot(snapshot):
    """Recalcula inclusive caches antigos; preserva as condições secundárias."""
    result = dict(snapshot)
    devices = {}
    for key, device in (snapshot.get('dispositivos') or {}).items():
        state = device_state(device)
        states = [state]
        if device.get('offline'):
            states.append('offline')
        devices[key] = dict(device, filter_state=state, filter_states=states)
    result['dispositivos'] = devices
    result['total_disp'] = len(devices)
    for state, field in (('alerta', 'total_alertas'), ('offline', 'total_offline'),
                         ('indisponivel', 'total_indisponivel'), ('ok', 'total_ok')):
        result[field] = sum(state in d['filter_states'] for d in devices.values())
    # Cada contador consulta sua condição; não há subtração entre cards.
    result['total_sem_perm'] = sum(bool(d.get('sem_permissao')) for d in devices.values())
    return result
