"""Reconcile legacy certificate metadata without probing hosts or accessing keys."""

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

from scripts.database.import_certificate_catalog import (
    SOURCE_ID, SOURCE_COLUMNS, ROW_COLUMNS, build_certificate_catalog,
)
from services.operational_postgres import SnapshotError, _identity, connect_collector

FIELDS = ('ordem', 'thumbprint_textual', 'thumbprint_normalizado', 'assunto', 'emissor',
          'vencimento_textual', 'vencimento_declarado')
SOURCE_FIELDS = ('id', 'arquivo_origem_sha256', 'digest_carga', 'origem_confirmada',
                 'host_origem', 'repositorio_origem', 'codigo_regional', 'coletado_em')


def _index(rows):
    result, orders = {}, set()
    for value in rows:
        row = tuple(value)
        if (len(row) != 7 or type(row[0]) is not int or row[0] <= 0
                or not isinstance(row[6], datetime) or row[6].utcoffset() is None):
            raise SnapshotError('Metadados SQL de certificados invalidos.')
        # Reuse the importer contract; never interpret a missing measurement or origin.
        raw = json.dumps({'thumbprint': row[1], 'subject': row[3], 'issuer': row[4],
                          'notAfter': row[5]}).encode()
        validated = build_certificate_catalog(raw).rows[0]
        if row[1:] != validated[1:] or row[2] in result or row[0] in orders:
            raise SnapshotError('Metadados SQL inconsistentes ou repetidos.')
        result[row[2]] = row
        orders.add(row[0])
    return result


def compare_rows(catalog, source, rows, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise SnapshotError('Auditoria exige horario com fuso.')
    if (source is None or len(source) != 8 or source[0] != SOURCE_ID
            or any(not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value)
                   for value in source[1:3])
            or source[3] is not False or any(value is not None for value in source[4:])):
        raise SnapshotError('Origem SQL fora do escopo legado nao confirmado.')
    expected, database = _index(catalog.rows), _index(rows)
    differences = Counter()
    equal = 0
    for key in expected.keys() & database.keys():
        changes = [name for name, left, right in zip(FIELDS, expected[key], database[key]) if left != right]
        differences.update(changes)
        equal += not changes
    missing = len(expected.keys() - database.keys())
    extras = len(database.keys() - expected.keys())
    expected_source = (SOURCE_ID, catalog.source_sha256, catalog.digest, False, None, None, None, None)
    source_changes = [name for name, left, right in zip(SOURCE_FIELDS, expected_source, source) if left != right]
    return {'certificados_no_relatorio': len(expected), 'certificados_no_banco': len(database),
            'comparacao_metadados': {'linhas_integralmente_iguais': equal,
                                    'ausentes_no_banco': missing, 'presentes_fora_do_relatorio': extras,
                                    'divergencias_por_campo': dict(sorted(differences.items())),
                                    'conteudo_confere': expected == database},
            'campos_da_fonte_divergentes': source_changes,
            'conteudo_integral_confere': expected == database and not source_changes,
            'validade_apenas_temporal_no_relatorio': catalog.summary(now)['validade_apenas_temporal'],
            'origem_confirmada': False, 'host_repositorio_regional_e_coleta_nao_inferidos': True,
            'confianca_criptografica_ou_uso_nao_validados': True,
            'ausencia_nao_comprova_remocao': True,
            'relatorio_e_banco_capturados_atomicamente': False}


def read_rows(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('SELECT ' + SOURCE_COLUMNS + ' FROM operacional.fontes_certificados_legados WHERE id=%s', (SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute('SELECT ' + ROW_COLUMNS + ' FROM operacional.certificados_legados WHERE fonte_id=%s ORDER BY ordem', (SOURCE_ID,))
        rows = cursor.fetchall()
    return source, rows


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = {'modo': 'auditoria_certificados_legados_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(), 'postgresql_acessado': False,
              'escopo': 'somente_metadados_do_relatorio_legado', 'coletor_executado': False,
              'equipamentos_consultados': False, 'cofre_acessado': False,
              'chaves_e_credenciais_acessadas': False, 'arquivos_modificados': False,
              'leitura_das_telas_alterada': False,
              'identidades_thumbprints_assuntos_e_credenciais_exportados': False}
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        path = ROOT / 'certificate_disk_report_acrab.json'
        raw = path.read_bytes()
        catalog = build_certificate_catalog(raw)
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            source, rows = read_rows(connection)
        if path.read_bytes() != raw:
            raise SnapshotError('Relatorio mudou durante a conferencia.')
        report.update(compare_rows(catalog, source, rows, datetime.now(timezone.utc)))
    except Exception:
        print(json.dumps({**report, 'erro': 'Relatorio legado ou SQL indisponiveis; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
