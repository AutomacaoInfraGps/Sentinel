"""Read-only reconciliation of admin evidence, approved baseline and PostgreSQL."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_admin_catalog import SOURCE_ID, TABLES, _identifier
from services.operational_admins import MARKER_SQL, read_current_snapshot
from services.operational_postgres import SnapshotError, _identity, connect_collector

DEVICE_FIELDS = ('chave_dispositivo', 'nome', 'tipo', 'codigo_regional', 'vinculo_regional',
                 'presente_no_cache', 'presente_na_baseline', 'consulta_valida',
                 'consulta_indisponivel', 'monitoramento_limitado', 'offline',
                 'sem_permissao', 'ultima_coleta_valida')
SOURCE_FIELDS = ('cache_sha256', 'baseline_sha256', 'firewalls_sha256',
                 'catalogo_regionais_sha256', 'fuso_origem', 'publicado_em')


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _hash(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _active(rows, size, key_size):
    active, historical = {}, 0
    seen = set()
    for value in rows:
        row = tuple(value)
        if len(row) != size + 1 or type(row[-1]) is not bool:
            raise SnapshotError('Estrutura SQL administrativa invalida.')
        key = row[:key_size]
        for item in key:
            _identifier(item)
        if key in seen:
            raise SnapshotError('Identidade administrativa duplicada.')
        seen.add(key)
        if row[-1]:
            active[key] = row[:-1]
        else:
            historical += 1
    return active, historical


def _comparison(expected, actual):
    return {'iguais': sum(expected[key] == actual[key] for key in expected.keys() & actual.keys()),
            'ausentes_no_banco': len(expected.keys() - actual.keys()),
            'presentes_fora_da_publicacao': len(actual.keys() - expected.keys()),
            'conteudo_confere': expected == actual}


def compare_rows(snapshot, source, devices, observed, approved, differences, marker):
    catalog = snapshot.catalog
    if (source is None or len(source) != 6 or not all(_hash(item) for item in source[:4])
            or not isinstance(source[4], str) or not _aware(source[5])):
        raise SnapshotError('Fonte administrativa SQL invalida.')
    if marker is not None and (len(marker) != 3 or not _aware(marker[0])
                               or not all(_hash(item) for item in marker[1:])):
        raise SnapshotError('Marcador administrativo invalido.')
    if source[5] > snapshot.captured_at or marker and marker[0] > snapshot.captured_at:
        raise SnapshotError('Publicacao SQL futura.')
    db_devices, old_devices = _active(devices, 13, 1)
    db_observed, old_observed = _active(observed, 3, 2)
    db_approved, old_approved = _active(approved, 2, 2)
    db_differences, old_differences = _active(differences, 3, 3)
    for row in db_devices.values():
        if (not isinstance(row[1], str) or not row[1].strip()
                or row[2] not in ('fortigate', 'fortimanager', 'fortianalyzer', 'nao_identificado')
                or row[4] not in ('unico', 'central_sem_regional', 'somente_baseline', 'ambiguo', 'nao_encontrado')
                or (row[4] == 'unico') != (row[3] is not None)
                or any(type(row[index]) is not bool for index in (5, 6))
                or not (row[5] or row[6])
                or any(row[index] is not None and type(row[index]) is not bool for index in range(7, 12))
                or row[7] is True and any(item is True for item in row[8:12])
                or row[12] is not None and (not _aware(row[12]) or row[12] > snapshot.captured_at)):
            raise SnapshotError('Dispositivo administrativo SQL invalido.')
    for row in db_observed.values():
        if row[2] not in ('consulta_valida_declarada', 'cache_sem_confirmacao_atual'):
            raise SnapshotError('Evidencia administrativa invalida.')
    for row in db_differences.values():
        if row[2] not in ('novo', 'removido', 'remocao_pendente'):
            raise SnapshotError('Categoria administrativa invalida.')
    expected_devices = {(row[0],): row for row in catalog.devices}
    expected_observed = {row[:2]: row for row in catalog.observed}
    expected_approved = {row[:2]: row for row in catalog.approved}
    expected_differences = {row: row for row in catalog.differences}
    changed = Counter()
    preserved_dates = 0
    for key in expected_devices.keys() & db_devices.keys():
        for index, (left, right) in enumerate(zip(expected_devices[key], db_devices[key])):
            if left != right:
                # The writer intentionally retains the last known successful collection.
                if index == 12 and left is None and right is not None:
                    preserved_dates += 1
                else:
                    changed[DEVICE_FIELDS[index]] += 1
    device_match = expected_devices.keys() == db_devices.keys() and not changed
    extras = db_observed.keys() - expected_observed.keys()
    complete = {row[0] for row in catalog.devices if row[5] and row[7] is True and row[-1] is not None}
    retained = sum(key[0] not in complete and db_observed[key][2] == 'cache_sem_confirmacao_atual'
                   for key in extras)
    observations = _comparison(expected_observed, db_observed)
    observations['contas_anteriores_preservadas_sem_confirmacao_atual'] = retained
    observations['compativel_com_preservacao'] = (
        observations['iguais'] == len(expected_observed) and retained == len(extras))
    baseline = _comparison(expected_approved, db_approved)
    declared = _comparison(expected_differences, db_differences)
    orphaned = sum((row[0],) not in db_devices for group in (db_observed, db_approved, db_differences)
                   for row in group.values())
    expected_source = (*catalog.hashes, catalog.source_timezone, catalog.published_at)
    source_changes = [name for name, left, right in zip(SOURCE_FIELDS, expected_source, source) if left != right]
    # Firewall/regional byte hashes may change with unrelated monitoring state.
    essential_source = all(source[index] == expected_source[index] for index in (0, 1, 4, 5))
    marker_match = bool(marker and tuple(marker[1:]) == (snapshot.digest, snapshot.config_hash))
    compatible = (essential_source and marker_match and device_match and not orphaned
                  and observations['compativel_com_preservacao'] and baseline['conteudo_confere']
                  and declared['conteudo_confere'])
    return {
        'dispositivos_na_publicacao': len(expected_devices), 'dispositivos_presentes_no_banco': len(db_devices),
        'historicos_preservados': dict(zip(TABLES[1:], (old_devices, old_observed, old_approved, old_differences))),
        'comparacao_dispositivos': {**_comparison(expected_devices, db_devices),
                                  'divergencias_por_campo': dict(sorted(changed.items())),
                                  'datas_anteriores_preservadas': preserved_dates,
                                  'compativel_com_preservacao': device_match},
        'comparacao_contas_observadas': observations, 'comparacao_baseline_aprovada': baseline,
        'comparacao_divergencias_declaradas': declared, 'contas_ou_divergencias_sem_dispositivo_presente': orphaned,
        'campos_da_fonte_divergentes': source_changes, 'marcador_confere_com_publicacao': marker_match,
        'publicacao_mais_nova': catalog.published_at > source[5],
        'banco_com_publicacao_mais_nova': catalog.published_at < source[5],
        'conteudo_publicado_compativel_com_sql': compatible,
        'conteudo_integral_confere': compatible and not source_changes
        and expected_devices == db_devices and observations['conteudo_confere'],
        'contas_nao_fundidas_por_nome_ou_caixa': True, 'ausencia_nao_comprova_remocao': True,
        'cache_e_banco_capturados_atomicamente': False,
    }


def read_rows(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('SELECT ' + ','.join(SOURCE_FIELDS) + ' FROM operacional.fontes_monitor_admins WHERE id=%s', (SOURCE_ID,))
        source = cursor.fetchone()
        rows = []
        for table, columns in zip(TABLES[1:], (','.join(DEVICE_FIELDS), 'chave_dispositivo,usuario,evidencia',
                                              'chave_dispositivo,usuario', 'chave_dispositivo,usuario,categoria')):
            cursor.execute('SELECT ' + columns + ',presente_na_fonte FROM operacional.' + table + ' WHERE fonte_id=%s', (SOURCE_ID,))
            rows.append(cursor.fetchall())
        cursor.execute(MARKER_SQL, (SOURCE_ID,))
        marker = cursor.fetchone()
    return source, *rows, marker


def inspect_rows(connection, snapshot):
    return compare_rows(snapshot, *read_rows(connection))


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = {'modo': 'auditoria_monitor_admins_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(), 'postgresql_acessado': False,
              'coletor_executado': False, 'equipamentos_consultados': False, 'arquivos_modificados': False,
              'leitura_das_telas_alterada': False, 'baseline_modificada': False,
              'contas_aprovadas_automaticamente': False, 'contas_identidades_e_credenciais_exportadas': False}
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
        print(json.dumps({**report, 'erro': 'Fontes administrativas ou SQL indisponiveis; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
