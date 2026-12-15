"""Read-only server inventory reconciliation, separate from ICMP and hardware telemetry."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_firewall_cache import _unique_keys
from services.operational_postgres import SnapshotError, _identity, connect_collector
from services.operational_server_postgres import MARKER_SQL, SERVER_FIELDS, prepare_server_snapshot

COLUMNS = ('codigo_regional', 'id_origem', *SERVER_FIELDS[1:])
INVENTORY = (0, 1, 2, 3, 4, 5, 6, 7, 9, 12)
OBSERVATION = (8, 10, 11)


def _text(value, required=False):
    return (value is None and not required or isinstance(value, str)
            and bool(value) and value == value.strip() and '\x00' not in value)


def _index(rows):
    result = {}
    for value in rows:
        row = tuple(value)
        if (len(row) != len(COLUMNS)
                or any(not _text(row[index], index in (0, 1, 2)) for index in (0, 1, 2, 3, 5, 6, 7, 8, 12))
                or row[0] != row[0].upper()
                or row[9] is not None and type(row[9]) is not bool
                or row[10] is not None and (not isinstance(row[10], datetime) or row[10].utcoffset() is None)
                or row[11] is not None and (type(row[11]) not in (int, float)
                                           or not math.isfinite(row[11]) or row[11] < 0)):
            raise SnapshotError('Estrutura de servidor invalida.')
        if row[4] is not None and str(ipaddress.ip_address(row[4])) != row[4]:
            raise SnapshotError('Endereco de servidor invalido.')
        key = (row[0], row[1].casefold())
        if key in result:
            raise SnapshotError('Identidade de servidor duplicada.')
        result[key] = row
    return result


def _regionals(rows):
    result = {}
    for value in rows:
        row = tuple(value)
        if (len(row) != 2 or not _text(row[0], True) or row[0] != row[0].upper()
                or not _text(row[1]) or row[0] in result):
            raise SnapshotError('Cadastro regional invalido.')
        result[row[0]] = row
    return result


def _present(rows, size):
    current, historical = [], 0
    for value in rows:
        row = tuple(value)
        if len(row) != size + 1 or type(row[-1]) is not bool:
            raise SnapshotError('Indicador de presenca invalido.')
        historical += not row[-1]
        if row[-1]:
            current.append(row[:-1])
    return current, historical


def compare_rows(snapshot, regional_rows, server_rows, marker):
    regionals, historical_regions = _present(regional_rows, 2)
    servers, historical_servers = _present(server_rows, len(COLUMNS))
    source, database = _index(snapshot.servers), _index(servers)
    local_regions, sql_regions = _regionals(snapshot.regionals), _regionals(regionals)
    if marker is not None and (len(marker) != 2 or not isinstance(marker[0], datetime)
                              or marker[0].utcoffset() is None or not isinstance(marker[1], str)
                              or not re.fullmatch('[0-9a-f]{64}', marker[1])):
        raise SnapshotError('Marcador de cadastro invalido.')
    equal, full = 0, 0
    differences = Counter()
    observations = Counter({name: 0 for name in ('iguais', 'cadastro_mais_novo', 'banco_mais_novo',
                                                'sem_horario_comparavel', 'conflito_na_mesma_observacao')})
    observation_fields = Counter()
    for key in source.keys() & database.keys():
        left, right = source[key], database[key]
        changed = [index for index in INVENTORY if left[index] != right[index]]
        differences.update(COLUMNS[index] for index in changed)
        equal += not changed
        full += left == right
        changed_observations = [index for index in OBSERVATION if left[index] != right[index]]
        observation_fields.update(COLUMNS[index] for index in changed_observations)
        observations['iguais'] += not changed_observations
        if left[10] is None or right[10] is None:
            observations['sem_horario_comparavel'] += 1
        elif left[10] == right[10]:
            observations['conflito_na_mesma_observacao'] += bool(changed_observations)
        else:
            observations['cadastro_mais_novo' if left[10] > right[10] else 'banco_mais_novo'] += 1
    region_equal = sum(local_regions[code] == sql_regions[code] for code in local_regions.keys() & sql_regions.keys())
    inventories_equal = (source.keys() == database.keys() and equal == len(source))
    regions_equal = local_regions.keys() == sql_regions.keys() and region_equal == len(local_regions)
    marker_equal = marker is not None and tuple(marker) == (snapshot.published_at, snapshot.digest)
    return {
        'servidores_no_cadastro': len(source), 'servidores_presentes_no_banco': len(database),
        'servidores_historicos_preservados': historical_servers,
        'regionais_no_cadastro': len(local_regions), 'regionais_presentes_no_banco': len(sql_regions),
        'regionais_historicas_preservadas': historical_regions,
        'regionais_integralmente_iguais': region_equal, 'cadastro_regional_confere': regions_equal,
        'regionais_publicadas_ausentes_no_banco': len(local_regions.keys() - sql_regions.keys()),
        'regionais_presentes_fora_do_cadastro': len(sql_regions.keys() - local_regions.keys()),
        'regionais_com_nome_divergente': sum(local_regions[code][1] != sql_regions[code][1]
                                            for code in local_regions.keys() & sql_regions.keys()),
        'servidores_presentes_sem_regional_presente': sum(row[0] not in sql_regions for row in database.values()),
        'servidores_sem_tipo_monitoramento_no_cadastro': sum(row[12] is None for row in source.values()),
        'servidores_sem_observacao_no_cadastro': sum(row[10] is None for row in source.values()),
        'comparacao_cadastro_servidores': {
            'iguais': equal, 'ausentes_no_banco': len(source.keys() - database.keys()),
            'presentes_no_banco_fora_do_cadastro': len(database.keys() - source.keys()),
            'divergencias_por_campo': dict(sorted(differences.items())), 'conteudo_confere': inventories_equal},
        'comparacao_observacoes': {**observations, 'divergencias_por_campo': dict(sorted(observation_fields.items()))},
        'linhas_integralmente_iguais': full, 'marcador_confere_com_cadastro': marker_equal,
        'marcador_compativel_com_projecao_anterior': bool(marker and marker[1] == snapshot.legacy_digest),
        'comparacao_publicacao': {
            'cadastro_mais_novo': bool(marker and snapshot.published_at > marker[0]),
            'banco_mais_novo': bool(marker and snapshot.published_at < marker[0]),
            'conflito_na_mesma_publicacao': bool(marker and snapshot.published_at == marker[0]
                                                and marker[1] not in (snapshot.digest, snapshot.legacy_digest))},
        'cadastro_publicado_confere_com_sql': inventories_equal and regions_equal and marker_equal,
        'conteudo_integral_confere': inventories_equal and regions_equal and marker_equal and full == len(source),
        'cadastro_e_banco_capturados_atomicamente': False,
        'observacoes_mais_novas_nao_substituidas': True,
    }


def read_rows(connection):
    with connection.cursor() as cursor:
        _configure_read(cursor)
        return _read_rows(cursor)


def _configure_read(cursor):
    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    cursor.execute("SET LOCAL statement_timeout='5s'")
    _identity(cursor)


def _read_rows(cursor):
    cursor.execute('SELECT codigo,nome,presente_no_cadastro FROM operacional.regionais')
    regionals = cursor.fetchall()
    fields = ','.join('host(ip)' if name == 'ip' else name for name in COLUMNS)
    cursor.execute('SELECT ' + fields + ',presente_no_snapshot FROM operacional.servidores')
    servers = cursor.fetchall()
    cursor.execute(MARKER_SQL)
    marker = cursor.fetchone()
    return regionals, servers, marker


def read_primary_rows(connection):
    """Read authority, projection and marker in one SQL snapshot, without files/vault."""
    from services.regional_structure_repository import READ_SQL, _decode
    with connection.cursor() as cursor:
        _configure_read(cursor)
        cursor.execute(READ_SQL)
        authority = _decode(cursor.fetchone())
        source = prepare_server_snapshot(authority.payload, allow_empty_regionals=True)
        state = _read_rows(cursor)
    return source, state, authority.revision


def inspect_rows(connection, snapshot):
    return compare_rows(snapshot, *read_rows(connection))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'estrutura_regionais.json')
    args = parser.parse_args(argv)
    report = {'modo': 'auditoria_cadastro_servidores_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
              'escopo': 'cadastro_servidores_sem_telemetria_hardware_ou_icmp',
              'postgresql_acessado': False, 'coletor_executado': False, 'equipamentos_consultados': False,
              'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
              'identidades_ips_e_credenciais_exportados': False}
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        from services import regional_structure_storage as storage
        primary = storage.enabled()
        if primary:
            storage.require_canonical_source(args.source)
        else:
            snapshot = prepare_server_snapshot(json.loads(args.source.read_bytes().decode('utf-8-sig'),
                                                         object_pairs_hook=_unique_keys))
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            if primary:
                snapshot, state, revision = read_primary_rows(connection)
                report.update(compare_rows(snapshot, *state))
                report.update(origem_cadastro='postgresql', revisao_cadastro_regional=revision,
                              cadastro_json_lido=False, cadastro_e_banco_capturados_atomicamente=True)
            else:
                report.update(inspect_rows(connection, snapshot))
    except Exception:
        print(json.dumps({**report, 'erro': 'Cadastro ou consulta SQL indisponivel; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
