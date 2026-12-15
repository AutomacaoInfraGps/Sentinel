"""Read-only SLA contact reconciliation; reports never contain names, addresses or labels."""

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

from scripts.database.import_sla_contacts import SOURCE_ID, ROLES, _text, _filled
from services.operational_postgres import SnapshotError, _identity, connect_collector
from services.operational_sla_contacts import MARKER_SQL, read_current_snapshot

ASSIGNMENT_FIELDS = ('codigo_regional', 'rotulo_regional_origem', 'rotulo_fortianalyzer_origem',
                     'regra_vinculo', 'linha_planilha_origem')
CONTACT_FIELDS = ('codigo_regional', 'papel', 'nome_origem', 'email_origem')
SOURCE_FIELDS = ('aba', 'arquivo_origem_sha256', 'catalogo_regionais_sha256')


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _hash(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _active(rows, size, key_size):
    active, seen, historical = {}, set(), 0
    for value in rows:
        row = tuple(value)
        if len(row) != size + 1 or type(row[-1]) is not bool:
            raise SnapshotError('Estrutura SQL de contatos invalida.')
        key = row[:key_size]
        if any(not isinstance(item, str) or not item.strip() for item in key) or key in seen:
            raise SnapshotError('Identidade SQL de contatos invalida ou duplicada.')
        seen.add(key)
        if row[-1]:
            active[key] = row[:-1]
        else:
            historical += 1
    return active, historical


def _comparison(expected, actual, fields):
    differences = Counter()
    equal = 0
    for key in expected.keys() & actual.keys():
        changed = [name for name, left, right in zip(fields, expected[key], actual[key]) if left != right]
        differences.update(changed)
        equal += not changed
    return {'iguais': equal, 'ausentes_no_banco': len(expected.keys() - actual.keys()),
            'presentes_fora_da_publicacao': len(actual.keys() - expected.keys()),
            'divergencias_por_campo': dict(sorted(differences.items())), 'conteudo_confere': expected == actual}


def compare_rows(snapshot, source, assignments, contacts, parents, marker):
    catalog = snapshot.catalog
    if (source is None or len(source) != 3 or _text(source[0], 128, required=True) != source[0]
            or not all(_hash(value) for value in source[1:])):
        raise SnapshotError('Fonte SQL de contatos invalida.')
    if marker is not None and (len(marker) != 3 or not _aware(marker[0])
                               or marker[0] > snapshot.captured_at or not all(_hash(value) for value in marker[1:])):
        raise SnapshotError('Marcador SQL de contatos invalido.')
    regions, old_regions = _active(assignments, 5, 1)
    people, old_people = _active(contacts, 4, 2)
    for row in regions.values():
        if (row[0] != _text(row[0], 120, required=True) or row[0] != row[0].upper()
                or _text(row[1], 240, required=True) != row[1] or _text(row[2], 500, required=True) != row[2]
                or row[3] not in ('identidade_normalizada_unica', 'alias_sla_verificado')
                or type(row[4]) is not int or row[4] < 2):
            raise SnapshotError('Vinculo SQL de contatos invalido.')
    roles = {role for role, _, _ in ROLES}
    for row in people.values():
        if (row[1] not in roles or row[2] is None and row[3] is None
                or any(value is not None and (_text(value, limit, required=True) != value or not _filled(value))
                       for value, limit in zip(row[2:], (500, 2000)))):
            raise SnapshotError('Contato SQL invalido.')
    parent_index = {}
    for row in parents:
        if (len(row) != 2 or not isinstance(row[0], str) or row[0] in parent_index or type(row[1]) is not bool):
            raise SnapshotError('Cadastro regional SQL invalido.')
        parent_index[row[0]] = row[1]
    expected_regions = {row[:1]: row for row in catalog.assignments}
    expected_people = {row[:2]: row for row in catalog.contacts}
    regional_comparison = _comparison(expected_regions, regions, ASSIGNMENT_FIELDS)
    contact_comparison = _comparison(expected_people, people, CONTACT_FIELDS)
    missing_parents = sum(code not in parent_index for code in catalog.regional_codes)
    absent_parents = sum(code in parent_index and not parent_index[code] for code in catalog.regional_codes)
    orphan_contacts = sum((row[0],) not in regions for row in people.values())
    orphan_regions = sum(parent_index.get(row[0]) is not True for row in regions.values())
    expected_source = (catalog.sheet, catalog.workbook_sha256, catalog.regionals_sha256)
    source_changes = [name for name, left, right in zip(SOURCE_FIELDS, expected_source, source) if left != right]
    marker_match = bool(marker and tuple(marker[1:]) == (snapshot.digest, snapshot.config_hash))
    compatible = (tuple(source[:2]) == expected_source[:2] and marker_match
                  and regional_comparison['conteudo_confere'] and contact_comparison['conteudo_confere']
                  and not (missing_parents or absent_parents or orphan_contacts or orphan_regions))
    return {'regionais_sla_na_publicacao': len(expected_regions), 'regionais_sla_presentes_no_banco': len(regions),
            'contatos_por_papel_na_publicacao': len(expected_people), 'contatos_por_papel_presentes_no_banco': len(people),
            'vinculos_regionais_historicos_preservados': old_regions, 'contatos_historicos_preservados': old_people,
            'comparacao_vinculos_regionais': regional_comparison, 'comparacao_contatos_por_papel': contact_comparison,
            'regionais_do_catalogo_ausentes_no_banco': missing_parents, 'regionais_do_catalogo_inativas_no_banco': absent_parents,
            'contatos_sem_vinculo_regional_presente': orphan_contacts, 'vinculos_sem_regional_presente': orphan_regions,
            'campos_da_fonte_divergentes': source_changes, 'marcador_confere_com_publicacao': marker_match,
            'conteudo_publicado_compativel_com_sql': compatible, 'conteudo_integral_confere': compatible and not source_changes,
            'por_papel_no_banco': dict(sorted(Counter(row[1] for row in people.values()).items())),
            'nomes_sem_email_no_banco': sum(row[2] is not None and row[3] is None for row in people.values()),
            'emails_sem_nome_no_banco': sum(row[3] is not None and row[2] is None for row in people.values()),
            'planilha_e_banco_capturados_atomicamente': False, 'pessoas_fundidas_automaticamente': False}


def read_rows(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('SELECT ' + ','.join(SOURCE_FIELDS) + ' FROM operacional.fontes_contatos_sla WHERE id=%s', (SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute('SELECT ' + ','.join(ASSIGNMENT_FIELDS) + ',presente_na_fonte FROM operacional.regionais_contatos_sla WHERE fonte_id=%s', (SOURCE_ID,))
        assignments = cursor.fetchall()
        cursor.execute('SELECT ' + ','.join(CONTACT_FIELDS) + ',presente_na_fonte FROM operacional.contatos_regionais_sla WHERE fonte_id=%s', (SOURCE_ID,))
        contacts = cursor.fetchall()
        cursor.execute('SELECT codigo,presente_no_cadastro FROM operacional.regionais')
        parents = cursor.fetchall()
        cursor.execute(MARKER_SQL, (SOURCE_ID,))
        marker = cursor.fetchone()
    return source, assignments, contacts, parents, marker


def inspect_rows(connection, snapshot):
    return compare_rows(snapshot, *read_rows(connection))


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = {'modo': 'auditoria_contatos_sla_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(), 'postgresql_acessado': False,
              'planilha_modificada': False, 'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
              'emails_enviados': False, 'equipamentos_consultados': False,
              'nomes_emails_rotulos_e_credenciais_exportados': False}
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
        print(json.dumps({**report, 'erro': 'Fonte de contatos ou SQL indisponiveis; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
