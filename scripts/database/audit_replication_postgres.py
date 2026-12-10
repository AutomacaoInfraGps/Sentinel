"""Read-only reconciliation of declared AD replication cache and PostgreSQL evidence."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_replication_catalog import SOURCE_ID, ROW_COLUMNS, TOTALS, _date, _number
from scripts.database.import_server_catalog import _text
from services.operational_postgres import SnapshotError, _identity, connect_collector
from services.operational_replication import MARKER_SQL, read_current_snapshot

FIELDS = tuple(ROW_COLUMNS.split(','))
SOURCE_FIELDS = ('arquivo_origem_sha256', 'digest_carga', 'fuso_legado', 'publicacao_textual',
                 'publicado_em_declarado', 'totais_declarados')


def _hash(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _present(rows, size):
    active, historical = [], 0
    for value in rows:
        row = tuple(value)
        if len(row) != size + 1 or type(row[-1]) is not bool:
            raise SnapshotError('Indicador de presenca de replicacao invalido.')
        if row[-1]:
            active.append(row[:-1])
        else:
            historical += 1
    return active, historical


def _index(rows, zone):
    result, orders = {}, set()
    for value in rows:
        row = tuple(value)
        if (len(row) != len(FIELDS) or type(row[0]) is not int or row[0] <= 0 or row[0] in orders
                or _text(row[1], 255, required=True) != row[1] or row[2] != row[1].casefold()
                or row[3] not in ('Origem', 'Destino') or not isinstance(row[4], str)
                or row[4].lower() not in ('ok', 'warning', 'error', 'unknown')
                or _text(row[5]) != row[5] or _text(row[12], 8000) != row[12]):
            raise SnapshotError('Estrutura de observacao de replicacao invalida.')
        for position in range(6, 10):
            if row[position] is not None:
                _number(row[position])
        text, stamp = _date(row[10], zone)
        if text != row[10] or stamp != row[11] or row[11] is not None and not _aware(row[11]):
            raise SnapshotError('Data declarada de replicacao invalida.')
        key = row[2:4]
        if key in result:
            raise SnapshotError('Nome completo e secao repetidos; nenhuma linha foi fundida.')
        result[key] = row
        orders.add(row[0])
    return result


def _errors(rows):
    result = {}
    for value in rows:
        row = tuple(value)
        if (len(row) != 2 or type(row[0]) is not int or row[0] <= 0 or row[0] in result
                or _text(row[1], 8000, required=True) != row[1]):
            raise SnapshotError('Estrutura de erro operacional invalida.')
        result[row[0]] = row
    return result


def compare_rows(snapshot, source_row, observation_rows, error_rows, marker):
    catalog = snapshot.catalog
    rows, old_rows = _present(observation_rows, len(FIELDS))
    errors, old_errors = _present(error_rows, 2)
    source = tuple(source_row) if source_row is not None else None
    if (source is None or len(source) != len(SOURCE_FIELDS) or not all(_hash(value) for value in source[:2])
            or not isinstance(source[2], str) or not _aware(source[4])
            or not isinstance(source[5], dict) or set(source[5]) != set(TOTALS)):
        raise SnapshotError('Fonte SQL de replicacao ausente ou invalida.')
    for value in source[5].values():
        _number(value)
    sql_zone = ZoneInfo(source[2])
    if _date(source[3], sql_zone) != (source[3], source[4]):
        raise SnapshotError('Publicacao declarada SQL invalida.')
    if marker is not None and (len(marker) != 3 or not _aware(marker[0]) or not all(_hash(value) for value in marker[1:])):
        raise SnapshotError('Marcador de replicacao invalido.')
    local = _index(catalog.rows, ZoneInfo(catalog.source_timezone))
    database = _index(rows, sql_zone)
    local_errors, sql_errors = _errors(catalog.errors), _errors(errors)
    if (source[4] > snapshot.captured_at or marker and marker[0] > snapshot.captured_at
            or any(row[11] is not None and row[11] > snapshot.captured_at for row in database.values())):
        raise SnapshotError('Declaracao SQL com horario futuro.')
    differences = Counter()
    equal = 0
    for key in local.keys() & database.keys():
        changed = [index for index, (left, right) in enumerate(zip(local[key], database[key])) if left != right]
        differences.update(FIELDS[index] for index in changed)
        equal += not changed
    expected_source = (catalog.source_sha256, catalog.digest, catalog.source_timezone, catalog.publication_text,
                       catalog.publication, dict(catalog.totals))
    source_differences = [name for name, left, right in zip(SOURCE_FIELDS, expected_source, source) if left != right]
    marker_matches = bool(marker and tuple(marker[1:]) == (snapshot.digest, snapshot.config_hash))
    observations_equal = local.keys() == database.keys() and equal == len(local)
    errors_equal = local_errors == sql_errors
    return {
        'registros_no_cache': len(local), 'registros_presentes_no_banco': len(database),
        'registros_historicos_preservados': old_rows, 'erros_historicos_preservados': old_errors,
        'controladores_distintos_no_cache': len({row[2] for row in local.values()}),
        'controladores_distintos_no_banco': len({row[2] for row in database.values()}),
        'comparacao_observacoes': {
            'linhas_integralmente_iguais': equal, 'ausentes_no_banco': len(local.keys() - database.keys()),
            'presentes_fora_do_cache': len(database.keys() - local.keys()),
            'divergencias_por_campo': dict(sorted(differences.items())), 'conteudo_confere': observations_equal},
        'comparacao_erros_operacionais': {
            'no_cache': len(local_errors), 'presentes_no_banco': len(sql_errors),
            'iguais': sum(local_errors[key] == sql_errors[key] for key in local_errors.keys() & sql_errors.keys()),
            'ausentes_no_banco': len(local_errors.keys() - sql_errors.keys()),
            'presentes_fora_do_cache': len(sql_errors.keys() - local_errors.keys()), 'conteudo_confere': errors_equal},
        'campos_da_fonte_divergentes': source_differences,
        'fuso_configurado_confere': source[2] == catalog.source_timezone,
        'totais_declarados_conferem': source[5] == dict(catalog.totals),
        'marcador_confere_com_cache': marker_matches,
        'cache_com_publicacao_mais_nova': catalog.publication > source[4],
        'sql_com_publicacao_mais_nova': catalog.publication < source[4],
        'conteudo_divergente_na_mesma_publicacao': catalog.publication == source[4] and bool(source_differences or not observations_equal or not errors_equal),
        'conteudo_publicado_confere_com_sql': not source_differences and marker_matches and observations_equal and errors_equal,
        'contadores_preservados_sem_reinterpretacao': True,
        'publicacao_nao_comprova_coleta_ad': True, 'ultima_replicacao_nao_comprova_sucesso': True,
        'regionais_inferidas': False, 'cache_e_banco_capturados_atomicamente': False,
    }


def read_rows(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('SELECT ' + ','.join(SOURCE_FIELDS) + ' FROM operacional.fontes_replicacao_ad WHERE id=%s', (SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute('SELECT ' + ROW_COLUMNS + ',presente_na_fonte FROM operacional.observacoes_replicacao_ad WHERE fonte_id=%s', (SOURCE_ID,))
        rows = cursor.fetchall()
        cursor.execute('SELECT ordem,mensagem_declarada,presente_na_fonte FROM operacional.erros_operacionais_replicacao_ad WHERE fonte_id=%s', (SOURCE_ID,))
        errors = cursor.fetchall()
        cursor.execute(MARKER_SQL, (SOURCE_ID,))
        marker = cursor.fetchone()
    return source, rows, errors, marker


def inspect_rows(connection, snapshot):
    return compare_rows(snapshot, *read_rows(connection))


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = {'modo': 'auditoria_replicacao_ad_declarada_e_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(), 'postgresql_acessado': False,
              'coletor_executado': False, 'repadmin_executado': False, 'ad_consultado': False,
              'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
              'identidades_ips_e_credenciais_exportados': False, 'mensagens_operacionais_exportadas': False}
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        snapshot = read_current_snapshot()
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            report.update(inspect_rows(connection, snapshot))
    except Exception:
        print(json.dumps({**report, 'erro': 'Fonte declarada ou consulta SQL indisponivel; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
