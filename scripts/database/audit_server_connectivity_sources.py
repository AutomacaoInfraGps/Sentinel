"""Audit shared ICMP files without ping, SQL, secrets, imports of collectors or writes."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_server_sources import _ip, _read_source, _text, catalog_records


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value)
        return result if result.utcoffset() is not None else None
    except ValueError:
        return None


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def observation_problems(data, now):
    """Validate evidence, keeping last confirmed status distinct from the latest attempt."""
    if not isinstance(data, dict):
        return ['estrutura_invalida']
    issues = []
    attempt = _stamp(data.get('tentativa_em'))
    if attempt is None:
        issues.append('tentativa_sem_horario_com_fuso')
    elif attempt > now:
        issues.append('tentativa_no_futuro')
    if type(data.get('coleta_status_confirmada')) is not bool:
        issues.append('confirmacao_nao_booleana')
    if data.get('coleta_status_origem') != 'icmp_ping':
        issues.append('origem_diferente_de_icmp_ping')
    if 'status' in data and data['status'] not in ('online', 'offline'):
        issues.append('status_invalido')
    for field in ('ultima_verificacao', 'coletado_em'):
        if data.get(field) is not None:
            stamp = _stamp(data[field])
            if stamp is None:
                issues.append(field + '_sem_fuso_ou_invalido')
            elif stamp > now or (attempt is not None and stamp > attempt):
                issues.append(field + '_posterior_a_tentativa_ou_no_futuro')
    if data.get('coleta_status_confirmada') is True:
        if data.get('status') not in ('online', 'offline'):
            issues.append('confirmado_sem_status')
        collected = _stamp(data.get('coletado_em'))
        checked = _stamp(data.get('ultima_verificacao'))
        if collected is None or checked is None:
            issues.append('confirmado_sem_horarios_validos')
        elif collected != checked:
            issues.append('horarios_confirmados_divergentes')
        if not _number(data.get('tempo_resposta')):
            issues.append('duracao_confirmada_invalida')
    elif data.get('coleta_status_confirmada') is False:
        if data.get('coletado_em') is not None:
            issues.append('inconclusivo_com_coleta_confirmada_preenchida')
        if 'status' in data and _stamp(data.get('ultima_verificacao')) is None:
            issues.append('status_preservado_sem_horario_confirmado')
    if data.get('tempo_resposta') is not None and not _number(data['tempo_resposta']):
        issues.append('duracao_invalida')
    return sorted(set(issues))


def _files(directory):
    try:
        return {path.name for path in directory.glob('*.json')}
    except OSError:
        return set()


def _monitor_info(payload, info, now):
    result = dict(info)
    if info['situacao'] != 'lido':
        return result
    if not isinstance(payload, dict):
        return {**result, 'situacao': 'estrutura_invalida'}
    mode = payload.get('modo')
    result['modo_declarado'] = mode if mode in ('coletando', 'concluido') else 'outro_ou_ausente'
    result['automatico'] = payload.get('automatico') is True
    for field in ('alvos', 'alvos_invalidos', 'concluidos', 'confirmados', 'inconclusivos',
                  'intervalo_alvo_segundos', 'limite_paralelo_por_processo'):
        value = payload.get(field)
        result[field] = value if type(value) is int and value >= 0 else None
    duration = payload.get('duracao_segundos')
    result['duracao_segundos'] = duration if _number(duration) else None
    for field in ('iniciado_em_utc', 'concluido_em_utc'):
        stamp = _stamp(payload.get(field))
        result[field + '_com_fuso_valido'] = stamp is not None
        if stamp is not None:
            result[field + '_idade_segundos'] = round((now - stamp).total_seconds(), 2)
    return result


def audit_sources(root=ROOT, now=None):
    root = Path(root)
    directory = root / 'output' / 'server_connectivity'
    catalog_path = root / 'estrutura_regionais.json'
    monitor_path = directory / '_monitor_status.json'
    catalog, catalog_info = _read_source(catalog_path)
    monitor, monitor_info = _read_source(monitor_path)
    files_before = _files(directory)
    bindings, identities = defaultdict(list), Counter()
    active_addresses = set()
    counters = Counter({field: 0 for field in ('servidores_no_cadastro', 'registros_invalidos',
                         'sem_id_textual', 'sem_ip_valido', 'inativos_explicitos')})
    catalog_valid = False
    if catalog_info['situacao'] == 'lido':
        try:
            records, metadata = catalog_records(catalog)
            catalog_info.update(metadata)
            counters['servidores_no_cadastro'] = len(records)
            for regional, server in records:
                if not isinstance(server, dict):
                    counters['registros_invalidos'] += 1
                    continue
                identifier = _text(server.get('id'))
                address = _ip(server.get('ip'))
                if identifier:
                    identities[(regional, identifier)] += 1
                else:
                    counters['sem_id_textual'] += 1
                if not address:
                    counters['sem_ip_valido'] += 1
                    continue
                bindings[address].append((regional, identifier))
                if server.get('ativo') is False:
                    counters['inativos_explicitos'] += 1
                else:
                    active_addresses.add(address)
            catalog_valid = not (metadata['listas_servidores_invalidas_ou_ausentes'] or counters['registros_invalidos'])
        except (ValueError, TypeError):
            catalog_info['situacao'] = 'estrutura_invalida'
    counters['identidades_regional_id_repetidas'] = sum(value > 1 for value in identities.values())
    counters['ips_unicos_no_cadastro'] = len(bindings)
    counters['ips_alvo_do_monitor'] = len(active_addresses)
    counters['ips_compartilhados_por_varios_registros'] = sum(len(rows) > 1 for rows in bindings.values())
    counters['ips_presentes_em_varias_regionais'] = sum(len({region for region, _ in rows}) > 1 for rows in bindings.values())
    catalog_info['contagens'] = dict(counters)

    # Do not import the live monitor: importing it creates a pool and loads lock helpers.
    snapshots = []
    expected = set()
    for address in sorted(active_addresses):
        name = sha256(address.encode('ascii')).hexdigest() + '.json'
        expected.add(name)
        payload, info = _read_source(directory / name)
        snapshots.append((payload, info))
    observed_at = now or datetime.now(timezone.utc)
    situations, problems, states, preserved, freshness, errors = (Counter() for _ in range(6))
    durations, ages = [], []
    for payload, info in snapshots:
        situations[info['situacao']] += 1
        if info['situacao'] != 'lido':
            continue
        issues = observation_problems(payload, observed_at)
        if issues:
            situations['observacoes_invalidas'] += 1
            problems.update(issues)
            continue
        situations['observacoes_validas'] += 1
        attempt = _stamp(payload['tentativa_em'])
        age = (observed_at - attempt).total_seconds()
        ages.append(age)
        freshness['tentativa_ate_60s' if age <= 60 else 'tentativa_61_a_300s' if age <= 300 else 'tentativa_acima_300s'] += 1
        if payload['coleta_status_confirmada']:
            states[payload['status']] += 1
            durations.append(payload['tempo_resposta'])
            checked_age = (observed_at - _stamp(payload['ultima_verificacao'])).total_seconds()
            freshness['confirmacao_ate_300s' if checked_age <= 300 else 'confirmacao_acima_300s'] += 1
        else:
            states['inconclusivo'] += 1
            previous = payload.get('status')
            preserved[previous if previous in ('online', 'offline') else 'sem_status_confirmado_anterior'] += 1
            code = payload.get('erro_coleta_codigo')
            errors[code if code in ('erro_execucao_ping', 'resposta_ping_nao_reconhecida') else 'outro_ou_ausente'] += 1
    _, catalog_after = _read_source(catalog_path)
    _, monitor_after = _read_source(monitor_path)
    files_after = _files(directory)

    def same(before, after):
        return before['situacao'] == after['situacao'] and before.get('sha256_arquivo') == after.get('sha256_arquivo')

    return {
        'modo': 'auditoria_conectividade_servidores_somente_leitura_sem_banco',
        'auditado_em_utc': observed_at.isoformat(),
        'fontes': {
            'cadastro_regional': catalog_info,
            'monitor': _monitor_info(monitor, monitor_info, observed_at),
            'observacoes_compartilhadas': {
                'diretorio_presente': directory.is_dir(), 'cadastro_com_estrutura_valida': catalog_valid,
                'alvos_esperados': len(expected), 'por_situacao_leitura': dict(situations),
                'problemas_de_validacao': dict(problems), 'resultados_da_ultima_tentativa_valida': dict(states),
                'status_anterior_preservado_em_inconclusivos': dict(preserved),
                'codigos_de_coleta_inconclusiva': dict(errors), 'frescor': dict(freshness),
                'duracao_verificacao_confirmada_segundos': {
                    'amostras': len(durations),
                    'media': round(sum(durations) / len(durations), 3) if durations else None,
                    'maximo': max(durations) if durations else None},
                'idade_maxima_tentativa_valida_segundos': round(max(ages), 2) if ages else None,
                'arquivos_hash_fora_dos_alvos_atuais': sum(bool(re.fullmatch(r'[0-9a-f]{64}\.json', name)) and name not in expected for name in files_before)}},
        'estabilidade_durante_auditoria': {
            'cadastro_inalterado': same(catalog_info, catalog_after),
            'marcador_monitor_inalterado': same(monitor_info, monitor_after),
            'lista_arquivos_inalterada': files_before == files_after,
            'snapshot_atomico': False},
        'vinculos_sql_conferidos': False, 'vinculos_aprovados_automaticamente': False,
        'ips_compartilhados_nao_fundem_identidades': True,
        'inconclusivo_nao_convertido_para_offline': True,
        'duracao_da_verificacao_nao_e_latencia_de_rede': True,
        'hardware_consultado': False, 'equipamentos_consultados': False,
        'postgresql_acessado': False, 'cofre_acessado': False,
        'identidades_ips_mensagens_e_credenciais_exportados': False, 'arquivos_modificados': False}


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    print(json.dumps(audit_sources(), indent=2, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
