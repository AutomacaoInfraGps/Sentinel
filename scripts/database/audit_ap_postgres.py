"""Read-only reconciliation of confirmed UniFi AP publication and SQL rows."""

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

from scripts.database.import_ap_catalog import AP_COLUMNS, SITE_COLUMNS, STATUSES
from services.operational_ap_postgres import PUBLICATION_PATH, _row_digest, load_ap_publication
from services.operational_postgres import SnapshotError, _identity, connect_collector


SITE_FIELDS = (*SITE_COLUMNS, 'coletado_em')


def _index(rows, *, sites=False):
    fields = SITE_FIELDS if sites else AP_COLUMNS
    result = {}
    for value in rows:
        row = tuple(value)
        if len(row) != len(fields):
            raise SnapshotError('Estrutura UniFi invalida.')
        for position in ((0, 1, 2, 4) if sites else (0, 1, 2, 3, 8)):
            if not isinstance(row[position], str) or not row[position].strip() or row[position] != row[position].strip():
                raise SnapshotError('Identidade ou cadastro UniFi invalido.')
        stamp = row[5 if sites else 11]
        if stamp is not None and (not isinstance(stamp, datetime) or stamp.utcoffset() is None):
            raise SnapshotError('Observacao UniFi sem fuso.')
        if sites:
            if row[3] is not None and (not isinstance(row[3], str) or not row[3].strip()):
                raise SnapshotError('Vinculo regional UniFi invalido.')
        else:
            if (not re.fullmatch(r'([0-9a-f]{2}:){5}[0-9a-f]{2}', row[1])
                    or int(row[1][:2], 16) & 1 or row[1] == '00:00:00:00:00:00'
                    or row[8] not in STATUSES
                    or any(row[p] is not None and (type(row[p]) is not int or row[p] < 0) for p in (9, 10))
                    or row[12] is not None and type(row[12]) is not bool):
                raise SnapshotError('Observacao de AP invalida.')
            if row[4] is not None:
                ipaddress.ip_address(row[4])
        if row[:2] in result:
            raise SnapshotError('Identidade UniFi duplicada. Nenhum registro foi fundido.')
        result[row[:2]] = row
    return result


def _compare(source, database, *, sites=False):
    fields = SITE_FIELDS if sites else AP_COLUMNS
    clock = 5 if sites else 11
    counts = Counter({name: 0 for name in (
        'linhas_integralmente_iguais', 'publicacao_mais_nova', 'banco_mais_novo',
        'sem_horario_comparavel', 'conflito_na_mesma_coleta',
    )})
    differences = Counter()
    for key in source.keys() & database.keys():
        left, right = source[key], database[key]
        changed = [index for index in range(len(fields)) if left[index] != right[index]]
        differences.update(fields[index] for index in changed)
        counts['linhas_integralmente_iguais'] += not changed
        if left[clock] is None or right[clock] is None:
            counts['sem_horario_comparavel'] += 1
        elif left[clock] == right[clock]:
            counts['conflito_na_mesma_coleta'] += bool(changed)
        elif left[clock] > right[clock]:
            counts['publicacao_mais_nova'] += 1
        else:
            counts['banco_mais_novo'] += 1
    return {**counts, 'ausentes_no_banco': len(source.keys() - database.keys()),
            'fora_da_publicacao_preservados': len(database.keys() - source.keys()),
            'divergencias_por_campo': dict(sorted(differences.items()))}


def compare_rows(publication, controller_rows, site_rows, ap_rows, marker_rows):
    controllers = {}
    for value in controller_rows:
        row = tuple(value)
        if (len(row) != 3 or any(not isinstance(item, str) or not item.strip() for item in row[:2])
                or type(row[2]) is not int or not 1 <= row[2] <= 65535 or row[0] in controllers):
            raise SnapshotError('Controladora SQL invalida.')
        controllers[row[0]] = row
    published = _index(publication.catalog.aps)
    sites = _index(publication.sites, sites=True)
    database = _index(ap_rows)
    database_sites = _index(site_rows, sites=True)
    markers = {}
    for value in marker_rows:
        row = tuple(value)
        if (len(row) != 4 or any(not isinstance(item, str) or not item for item in row[:2])
                or not isinstance(row[2], datetime) or row[2].utcoffset() is None
                or not isinstance(row[3], str) or not re.fullmatch('[0-9a-f]{64}', row[3])
                or row[:2] in markers):
            raise SnapshotError('Marcador de AP invalido.')
        markers[row[:2]] = row[2:]
    matched = sum(markers.get(key) == (row[11], _row_digest(publication, row)) for key, row in published.items())
    ap_comparison = _compare(published, database)
    site_comparison = _compare(sites, database_sites, sites=True)
    controller_matches = controllers.get(publication.catalog.controller[0]) == publication.catalog.controller[:3]
    bound = sum(database_sites.get((row[0], row[2]), (None,) * 6)[3] is not None for row in database.values())
    return {
        'sites_na_publicacao': len(sites), 'sites_no_banco': len(database_sites),
        'aps_na_publicacao_confirmada': len(published), 'aps_no_banco': len(database),
        'aps_no_banco_sem_coleta_explicita': sum(row[11] is None for row in database.values()),
        'aps_no_banco_com_regional': bound, 'aps_no_banco_sem_regional': len(database) - bound,
        'aps_no_banco_sem_site': sum((row[0], row[2]) not in database_sites for row in database.values()),
        'aps_com_site_divergente': sum(published[key][2] != database[key][2] for key in published.keys() & database.keys()),
        'sites_com_vinculo_regional_divergente': sum(
            sites[key][3:5] != database_sites[key][3:5] for key in sites.keys() & database_sites.keys()),
        'comparacao_aps': ap_comparison, 'comparacao_sites': site_comparison,
        'por_status_na_publicacao': dict(sorted(Counter(row[8] for row in published.values()).items())),
        'por_status_no_banco': dict(sorted(Counter(row[8] for row in database.values()).items())),
        'controladora_confere_com_publicacao': controller_matches,
        'marcadores_conferidos_com_publicacao': matched,
        'marcadores_pendentes_ou_divergentes': len(published) - matched,
        'conteudo_publicado_confere_com_sql': (
            controller_matches and matched == len(published)
            and ap_comparison['linhas_integralmente_iguais'] == len(published)
            and site_comparison['linhas_integralmente_iguais'] == len(sites)),
        'publicacao_e_banco_capturados_atomicamente': False,
        'ausencia_na_publicacao_nao_significa_remocao': True,
    }


def inspect_rows(connection, publication):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('SELECT id,host,porta FROM operacional.controladoras_unifi')
        controllers = cursor.fetchall()
        cursor.execute('SELECT ' + ','.join(SITE_FIELDS) + ' FROM operacional.sites_unifi')
        sites = cursor.fetchall()
        fields = ','.join('host(ip)' if name == 'ip' else name for name in AP_COLUMNS)
        cursor.execute('SELECT ' + fields + ' FROM operacional.aps_unifi')
        aps = cursor.fetchall()
        cursor.execute('SELECT controladora_id,mac,coletado_em,conteudo_sha256 FROM operacional.sincronizacoes_aps')
        markers = cursor.fetchall()
    return compare_rows(publication, controllers, sites, aps, markers)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication', type=Path, default=PUBLICATION_PATH)
    args = parser.parse_args(argv)
    report = {
        'modo': 'auditoria_publicacao_aps_unifi_e_postgresql_somente_leitura',
        'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
        'postgresql_acessado': False, 'coletor_executado': False, 'controladora_consultada': False,
        'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        publication = load_ap_publication(args.publication)
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            report.update(inspect_rows(connection, publication))
    except Exception:
        print(json.dumps({**report, 'erro': 'Publicacao ou consulta SQL indisponivel; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
