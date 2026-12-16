"""Freeze whitelisted ICMP observations; optional read-only SQL identity check on Rigel."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _unique_object
from scripts.database.audit_server_connectivity_sources import observation_problems, _stamp

SOURCE = 'sentinel_conectividade_servidores_icmp'
MAX_AGE = 300
FIELDS = {'codigo_regional', 'id_origem', 'ip', 'tentativa_em', 'confirmada',
          'status_ultimo_confirmado', 'ultima_confirmacao_em',
          'duracao_ultima_verificacao_segundos', 'erro_coleta_codigo'}
ENVELOPE = {'version', 'fonte', 'capturado_em', 'sha256_cadastro', 'sha256_observacoes_origem',
            'sha256_projecao', 'digest_carga', 'observacoes', 'snapshot_atomico'}
ERROR_CODES = (None, 'erro_execucao_ping', 'resposta_ping_nao_reconhecida')


class CaptureError(ValueError):
    """Fixed diagnostics only; never include source values."""


def _encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _hash(value):
    return sha256(_encode(value)).hexdigest()


def _reject_constant(_value):
    raise ValueError('Non-finite number')


def _json(raw):
    if len(raw) > 32 * 1024 * 1024:
        raise CaptureError('Arquivo acima do limite de leitura.')
    try:
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise CaptureError('JSON invalido, nao finito ou com chaves duplicadas.') from None


def _read(path):
    raw = path.read_bytes()
    payload = _json(raw)
    if path.read_bytes() != raw:
        raise CaptureError('Fonte mudou durante a leitura. Repita a captura.')
    return payload, sha256(raw).hexdigest()


def _identifier(value, length):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > length or '\x00' in value:
        raise CaptureError('Identidade ausente ou fora do formato permitido.')
    return value


def _time(value):
    stamp = _stamp(value)
    if stamp is None:
        raise CaptureError('Horario completo com fuso obrigatorio.')
    return stamp.astimezone(timezone.utc).isoformat()


def _address(value):
    if not isinstance(value, str):
        raise CaptureError('Endereco de servidor invalido.')
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        raise CaptureError('Endereco de servidor invalido.') from None


def _targets(catalog, *, allow_empty=False):
    regions = catalog.get('regionais') if isinstance(catalog, dict) else None
    if not isinstance(regions, dict) or not regions:
        raise CaptureError('Cadastro regional vazio ou invalido.')
    identities, addresses, result = set(), set(), []
    for code, regional in regions.items():
        _identifier(code, 120)
        if code != code.upper():
            raise CaptureError('Codigo regional fora do padrao SQL.')
        servers = regional.get('servidores') if isinstance(regional, dict) else None
        if not isinstance(servers, list):
            raise CaptureError('Lista de servidores invalida.')
        for server in servers:
            if not isinstance(server, dict):
                raise CaptureError('Registro de servidor invalido.')
            identifier = _identifier(server.get('id'), 240)
            key = (code, identifier.casefold())
            if key in identities:
                raise CaptureError('Identidade repetida; nenhum vinculo sera escolhido.')
            identities.add(key)
            if server.get('ativo') is not None and type(server['ativo']) is not bool:
                raise CaptureError('Indicador ativo invalido.')
            if server.get('ativo') is False:
                continue
            address = _address(server.get('ip'))
            if address in addresses:
                raise CaptureError('IP compartilhado por servidores ativos; exige revisao de vinculos.')
            addresses.add(address)
            result.append((code, identifier, address))
    if not result and not allow_empty:
        raise CaptureError('Cadastro sem alvos ativos; captura bloqueada.')
    return sorted(result)


def _rows(records, captured):
    if not isinstance(records, list) or not 0 < len(records) <= 10000:
        raise CaptureError('Lista de observacoes vazia ou invalida.')
    result, identities, addresses = [], set(), set()
    for row in records:
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise CaptureError('Campos da observacao fora do escopo permitido.')
        code = _identifier(row['codigo_regional'], 120)
        identifier = _identifier(row['id_origem'], 240)
        address = _address(row['ip'])
        key = (code, identifier.casefold())
        if code != code.upper() or key in identities or address in addresses:
            raise CaptureError('Vinculos duplicados ou codigo regional invalido.')
        identities.add(key)
        addresses.add(address)
        if row['erro_coleta_codigo'] not in ERROR_CODES:
            raise CaptureError('Codigo de erro de coleta fora do escopo permitido.')
        evidence = dict(tentativa_em=row['tentativa_em'], coleta_status_confirmada=row['confirmada'],
                        coleta_status_origem='icmp_ping',
                        coletado_em=row['ultima_confirmacao_em'] if row['confirmada'] is True else None,
                        ultima_verificacao=row['ultima_confirmacao_em'],
                        tempo_resposta=row['duracao_ultima_verificacao_segundos'])
        if row['status_ultimo_confirmado'] is not None:
            evidence['status'] = row['status_ultimo_confirmado']
        if observation_problems(evidence, datetime.fromisoformat(captured)):
            raise CaptureError('Observacao de conectividade invalida ou contraditoria.')
        attempt = _time(row['tentativa_em'])
        if (datetime.fromisoformat(captured) - datetime.fromisoformat(attempt)).total_seconds() > MAX_AGE:
            raise CaptureError('Tentativa de conectividade antiga; aguarde o monitor e repita.')
        status = row['status_ultimo_confirmado']
        checked = row['ultima_confirmacao_em']
        duration = row['duracao_ultima_verificacao_segundos']
        if (status is None) != (checked is None) or (status is None and duration is not None):
            raise CaptureError('Resultado anterior sem horario ou duracao sem resultado.')
        if row['confirmada'] is True and row['erro_coleta_codigo'] is not None:
            raise CaptureError('Confirmacao com codigo de falha de coleta.')
        result.append({**row, 'ip': address, 'tentativa_em': attempt,
                       'ultima_confirmacao_em': _time(checked) if checked is not None else None})
    return sorted(result, key=lambda row: (row['codigo_regional'], row['id_origem']))


def capture_current(root=ROOT, now=None):
    root = Path(root)
    path = root / 'estrutura_regionais.json'
    from services import regional_structure_storage as storage
    primary = storage.enabled()
    source = None
    if primary:
        source = storage.capture_connectivity_source(path)
        if source.backend != 'postgresql':
            raise CaptureError('Origem regional mudou durante a captura.')
        catalog, catalog_hash = _json(source.content), sha256(source.content).hexdigest()
    else:
        catalog, catalog_hash = _read(path)
    targets = _targets(catalog)
    observations, origin_hashes = [], []
    for code, identifier, address in targets:
        name = sha256(address.encode('ascii')).hexdigest() + '.json'
        observation, digest = _read(root / 'output' / 'server_connectivity' / name)
        if not isinstance(observation, dict):
            raise CaptureError('Observacao ausente ou invalida; aguarde o monitor.')
        origin_hashes.append((name, digest))
        observations.append((code, identifier, address, observation))
    captured = _time((now or datetime.now(timezone.utc)).isoformat())
    records = []
    for code, identifier, address, observation in observations:
        if observation_problems(observation, datetime.fromisoformat(captured)):
            raise CaptureError('Observacao de conectividade invalida; execute a auditoria.')
        records.append(dict(codigo_regional=code, id_origem=identifier, ip=address,
                            tentativa_em=observation['tentativa_em'], confirmada=observation['coleta_status_confirmada'],
                            status_ultimo_confirmado=observation.get('status'),
                            ultima_confirmacao_em=observation.get('ultima_verificacao'),
                            duracao_ultima_verificacao_segundos=observation.get('tempo_resposta'),
                            erro_coleta_codigo=observation.get('erro_coleta_codigo')))
    records = _rows(records, captured)
    unchanged = (storage.connectivity_source_unchanged(path, source) if primary else
                 not storage.enabled() and sha256(path.read_bytes()).hexdigest() == catalog_hash)
    if not unchanged:
        raise CaptureError('Cadastro mudou durante a captura. Repita a operacao.')
    payload = dict(version=1, fonte=SOURCE, capturado_em=captured, sha256_cadastro=catalog_hash,
                   sha256_observacoes_origem=_hash(sorted(origin_hashes)), sha256_projecao=_hash(records),
                   observacoes=records, snapshot_atomico=False)
    payload['digest_carga'] = _hash(payload)
    return payload


def validate_capture(raw):
    payload = _json(raw)
    if not isinstance(payload, dict) or set(payload) != ENVELOPE:
        raise CaptureError('Formato de captura invalido.')
    if type(payload['version']) is not int or payload['version'] != 1 or payload['fonte'] != SOURCE or payload['snapshot_atomico'] is not False:
        raise CaptureError('Fonte, versao ou declaracao de captura invalida.')
    for key in ('sha256_cadastro', 'sha256_observacoes_origem', 'sha256_projecao', 'digest_carga'):
        if not isinstance(payload[key], str) or not re.fullmatch(r'[0-9a-f]{64}', payload[key]):
            raise CaptureError('Hash invalido.')
    captured = _time(payload['capturado_em'])
    records = _rows(payload['observacoes'], captured)
    if captured != payload['capturado_em'] or records != payload['observacoes']:
        raise CaptureError('Captura nao canonica.')
    if _hash(records) != payload['sha256_projecao'] or _hash({k: v for k, v in payload.items() if k != 'digest_carga'}) != payload['digest_carga']:
        raise CaptureError('Captura alterada; hashes divergentes.')
    return payload


def summary(payload):
    rows = payload['observacoes']
    return {key: payload[key] for key in ('version', 'fonte', 'capturado_em', 'sha256_cadastro',
            'sha256_observacoes_origem', 'sha256_projecao', 'digest_carga', 'snapshot_atomico')} | {
        'servidores': len(rows), 'regionais_dos_servidores': len({row['codigo_regional'] for row in rows}),
        'por_resultado_da_tentativa': dict(Counter(row['status_ultimo_confirmado'] if row['confirmada'] else 'inconclusivo' for row in rows)),
        'inconclusivos_com_resultado_anterior': sum(not row['confirmada'] and row['status_ultimo_confirmado'] is not None for row in rows),
        'vinculos_sql_conferidos': False, 'coletor_executado': False, 'hardware_consultado': False,
        'postgresql_acessado': False, 'credenciais_exportadas': False, 'arquivos_origem_modificados': False,
        'sincronizacao_automatica_conectividade': False}


def destination_status(cursor, payload):
    cursor.execute('SELECT codigo FROM operacional.regionais WHERE presente_no_cadastro')
    regions = {row[0] for row in cursor.fetchall()}
    cursor.execute('SELECT codigo_regional,id_origem,host(ip),ativo,presente_no_snapshot FROM operacional.servidores')
    servers = {(row[0], row[1]): row[2:] for row in cursor.fetchall()}
    active = {key: row for key, row in servers.items() if row[1] is not False and row[2]}
    addresses = Counter(row[0] for row in active.values() if row[0] is not None)
    records = payload['observacoes']
    keys = {(row['codigo_regional'], row['id_origem']) for row in records}
    missing = moved = unavailable = shared = 0
    for row in records:
        destination = servers.get((row['codigo_regional'], row['id_origem']))
        if destination is None:
            missing += 1
            continue
        address, enabled, present = destination
        moved += address != row['ip']
        unavailable += not present or enabled is False
        shared += addresses[address] > 1 if address is not None else False
    missing_regions = len({row['codigo_regional'] for row in records} - regions)
    outside = len(set(active) - keys)
    return dict(regionais_ausentes_ou_fora_do_cadastro=missing_regions, servidores_ausentes=missing,
                servidores_com_ip_divergente=moved, servidores_inativos_ou_fora_do_snapshot=unavailable,
                servidores_com_ip_compartilhado_no_banco=shared,
                servidores_ativos_do_banco_fora_da_captura=outside,
                destino_compativel=not any((missing_regions, missing, moved, unavailable, shared, outside)),
                tabelas_conectividade_conferidas=False, vinculos_existentes_modificados=False)


def inspect_destination(connection, payload):
    from services.operational_postgres import _identity

    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        return destination_status(cursor, payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, help='Revalida uma captura congelada, sem ler o cache atual.')
    parser.add_argument('--capture', type=Path, help='Grava uma captura nova, sem sobrescrever arquivos.')
    parser.add_argument('--check-database', action='store_true', help='Com --source, confere vinculos somente leitura no Rigel.')
    args = parser.parse_args(argv)
    phase = 'captura'
    try:
        if args.source and args.capture:
            raise CaptureError('--source e --capture nao podem ser combinados.')
        if args.check_database and (not args.source or args.capture):
            raise CaptureError('Conferencia SQL exige --source congelado, sem --capture.')
        if args.check_database and os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
            raise CaptureError('Execute a conferencia SQL somente no Rigel.')
        if args.source:
            payload, _ = _read(args.source)
            payload = validate_capture(_encode(payload))
        else:
            from services.regional_structure_storage import enabled
            primary = enabled()
            payload = capture_current()
            if enabled() != primary:
                raise CaptureError('Origem regional mudou durante a captura.')
            validate_capture(_encode(payload))
        if args.capture:
            with args.capture.open('xb') as stream:
                stream.write(_encode(payload))
        result = {'modo': 'captura_congelada_sem_postgresql' if args.capture else 'simulacao_sem_conexao_ao_banco', **summary(payload)}
        if not args.source and primary:
            result.update(modo='captura_congelada_com_origem_sql' if args.capture else 'conferencia_origem_sql_somente_leitura', postgresql_acessado=True,
                          origem_catalogo_regional='postgresql', base_hash_catalogo_regional='projecao_sql_versionada')
        if args.check_database:
            from services.operational_postgres import connect_collector

            phase = 'conexao'
            with connect_collector(read_only=True) as connection:
                phase = 'conferencia_destino'
                result['banco'] = inspect_destination(connection, payload)
            result.update(modo='conferencia_destino_somente_leitura', postgresql_acessado=True, vinculos_sql_conferidos=True)
        print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))
        return 0
    except CaptureError as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        if phase in ('conexao', 'conferencia_destino'):
            from scripts.database.import_firewall_cache import _database_error

            print(str(_database_error(phase, exc)), file=sys.stderr)
        else:
            print('Falha na leitura ou captura de conectividade. Valores e caminhos omitidos.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
