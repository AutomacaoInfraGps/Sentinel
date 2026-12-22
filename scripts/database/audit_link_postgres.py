"""Read-only field comparison of current links, retained publication and SQL evidence."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_link_catalog import COLUMNS, build_link_catalog
from scripts.database.import_switch_catalog import _load
from services.operational_link_postgres import (
    CATALOG_PATH, PUBLICATION_PATH, _row_digest, load_link_publication, prepare_link_snapshot,
)
from services.operational_postgres import SOURCE_TIMEZONE, SnapshotError, _identity, connect_collector


FIELDS = (*COLUMNS, 'coleta_status_origem')
OBSERVATION = {12, 13, 15, 16, 17, 20, 21, 22, 24}


def _ip(value):
    if value is None:
        return None
    address = ipaddress.ip_interface(str(value))
    return str(address.ip) if address.network.prefixlen == address.max_prefixlen else str(address)


def _index(rows):
    indexed = {}
    for row in rows:
        if (len(row) != len(FIELDS) or any(not isinstance(key, str) or not key for key in row[:2])
                or type(row[23]) is not bool):
            raise SnapshotError('Estrutura de links invalida.')
        for stamp in (row[21], row[22]):
            if stamp is not None and (not isinstance(stamp, datetime) or stamp.utcoffset() is None):
                raise SnapshotError('Observacao de links sem fuso.')
        normalized = list(row)
        normalized[9] = _ip(row[9])
        for index in (21, 22):
            if normalized[index] is not None:
                normalized[index] = normalized[index].astimezone(timezone.utc)
        key = tuple(row[:2])
        if key in indexed:
            raise SnapshotError('Identidades de links duplicadas.')
        indexed[key] = tuple(normalized)
    return indexed


def _compare(source, destination):
    counts = Counter({key: 0 for key in (
        'linhas_integralmente_iguais', 'origem_mais_nova', 'destino_mais_novo',
        'sem_horario_comparavel', 'conflito_na_mesma_coleta', 'cadastro_divergente',
    )})
    fields = Counter()
    for key in source.keys() & destination.keys():
        left, right = source[key], destination[key]
        different = {index for index in range(len(FIELDS)) if left[index] != right[index]}
        fields.update(FIELDS[index] for index in different)
        counts['linhas_integralmente_iguais'] += not different
        counts['cadastro_divergente'] += bool(different - OBSERVATION)
        if left[22] is None or right[22] is None:
            counts['sem_horario_comparavel'] += 1
        elif left[22] == right[22]:
            counts['conflito_na_mesma_coleta'] += bool(different & OBSERVATION)
        elif left[22] > right[22]:
            counts['origem_mais_nova'] += 1
        else:
            counts['destino_mais_novo'] += 1
    return {
        **counts, 'ausentes_no_destino': len(source.keys() - destination.keys()),
        'extras_no_destino': len(destination.keys() - source.keys()),
        'divergencias_por_campo': dict(sorted(fields.items())),
    }


def compare_rows(publication, database_rows, marker_rows, current_rows, confirmed_rows):
    published = _index(publication.rows)
    current = _index([(*row, None) for row in current_rows])
    confirmed = _index(confirmed_rows)
    if not confirmed.keys() <= current.keys():
        raise SnapshotError('Coleta confirmada fora do catalogo atual.')
    all_rows, active = [], []
    for row in database_rows:
        if len(row) != len(FIELDS) + 1 or type(row[-1]) is not bool:
            raise SnapshotError('Indicador SQL de presenca invalido.')
        all_rows.append(row[:-1])
        if row[-1]:
            active.append(row[:-1])
    _index(all_rows)
    database = _index(active)
    markers = {}
    for row in marker_rows:
        if (len(row) != 4 or tuple(row[:2]) in markers
                or not isinstance(row[2], datetime) or row[2].utcoffset() is None
                or not isinstance(row[3], str) or not re.fullmatch(r'[0-9a-f]{64}', row[3])):
            raise SnapshotError('Marcadores de links invalidos.')
        markers[tuple(row[:2])] = tuple(row[2:])
    matched = sum(markers.get(row[:2]) == (row[22], _row_digest(row)) for row in publication.rows)
    comparison = _compare(published, database)
    return {
        'links_no_catalogo_atual': len(current), 'links_atuais_com_coleta_confirmada': len(confirmed),
        'links_atuais_sem_coleta_confirmada': len(current.keys() - confirmed.keys()),
        'links_na_publicacao_acumulada': len(published), 'links_presentes_no_banco': len(database),
        'registros_sql_nao_presentes_preservados': len(all_rows) - len(active),
        'links_presentes_sql_sem_coleta_explicita': sum(row[22] is None for row in database.values()),
        'publicados_fora_do_catalogo_atual': len(published.keys() - current.keys()),
        'atuais_sem_observacao_na_publicacao': len(current.keys() - published.keys()),
        'observacoes_preservadas_de_atuais_sem_coleta_confirmada': len((current.keys() & published.keys()) - confirmed.keys()),
        'sql_presente_fora_da_publicacao': len(database.keys() - published.keys()),
        'sql_presente_fora_do_catalogo_atual': len(database.keys() - current.keys()),
        'comparacao_publicacao_banco': comparison,
        'comparacao_confirmados_atuais_publicacao': _compare(confirmed, published),
        'marcadores_conferidos_com_publicacao': matched,
        'marcadores_pendentes_ou_divergentes': len(published) - matched,
        'conteudo_publicado_confere_com_sql': (
            comparison['linhas_integralmente_iguais'] == len(published)
            and not comparison['ausentes_no_destino'] and matched == len(published)),
        'fontes_e_banco_capturados_atomicamente': False,
    }


def inspect_rows(connection, publication, current_rows, confirmed_rows):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        fields = ','.join('ip::text' if field == 'ip' else field for field in FIELDS)
        cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.links_internet')
        rows = cursor.fetchall()
        cursor.execute('''SELECT codigo_regional,id_origem,coletado_em,conteudo_sha256
            FROM operacional.sincronizacoes_links''')
        markers = cursor.fetchall()
    return compare_rows(publication, rows, markers, current_rows, confirmed_rows)


def inspect_primary_rows(connection):
    from services.regional_structure_repository import READ_SQL, _decode
    from services.link_reader import prepare_primary_snapshot
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute(READ_SQL)
        authority = _decode(cursor.fetchone())
        fields = ','.join('ip::text' if field == 'ip' else field for field in FIELDS)
        cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.links_internet')
        rows = cursor.fetchall()
        cursor.execute('''SELECT codigo_regional,id_origem,coletado_em,conteudo_sha256
            FROM operacional.sincronizacoes_links''')
        markers = cursor.fetchall()
        selected = prepare_primary_snapshot(authority.payload, rows, markers, datetime.now(timezone.utc))
    return {'origem_catalogo': 'postgresql', 'revisao_catalogo': authority.revision,
            'base_conferencia': 'agregado_sql_observacoes_e_marcadores',
            'links_atuais_confirmados_e_validados': len(selected),
            'conteudo_atual_confirmado_confere_com_sql': True,
            'historico_sql_nao_adotado_como_atual': True,
            'cadastro_json_lido': False, 'checkpoint_json_lido': False,
            'fontes_e_banco_capturados_atomicamente': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    report = {
        'modo': 'auditoria_links_publicacao_catalogo_e_sql_somente_leitura',
        'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
        'postgresql_acessado': False, 'coletor_executado': False,
        'equipamentos_consultados': False, 'arquivos_modificados': False,
        'leitura_das_telas_alterada': False, 'identidades_ips_e_credenciais_exportados': False,
    }
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        from services import regional_structure_storage as storage
        primary = storage.enabled()
        if primary:
            storage.require_canonical_source(CATALOG_PATH)
        else:
            publication = load_link_publication(PUBLICATION_PATH)
            raw = CATALOG_PATH.read_bytes()
            catalog = build_link_catalog(raw, SOURCE_TIMEZONE)
            payload = _load(raw)
            has_confirmed = any(
                item.get('coleta_status_confirmada') is True
                for entry in payload['regionais'].values() for item in entry.get('links_internet_auto', []))
            confirmed = prepare_link_snapshot(payload, datetime.now(timezone.utc)).rows if has_confirmed else ()
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            result = (inspect_primary_rows(connection) if primary else
                      inspect_rows(connection, publication, catalog.rows, confirmed))
        if storage.enabled() != primary:
            raise SnapshotError('Origem alterada durante a auditoria.')
        report.update(result)
    except Exception:
        print(json.dumps({**report, 'erro': 'Auditoria indisponivel; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
