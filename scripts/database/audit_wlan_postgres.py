"""Read-only configured WLAN publication/SQL comparison; never infer runtime or removal."""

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

from scripts.database.audit_ap_postgres import SITE_FIELDS, _index as _site_index
from scripts.database.import_wlan_catalog import COLUMNS
from services.operational_wlan_postgres import PUBLICATION_PATH, _row_digest, load_wlan_publication
from services.operational_postgres import SnapshotError, _identity, connect_collector
from services.unifi_wlan_collection import _identifier


def _index(rows):
    result = {}
    for value in rows:
        row = tuple(value)
        if len(row) != len(COLUMNS):
            raise SnapshotError('Estrutura WLAN invalida.')
        if not isinstance(row[0], str) or not row[0].strip() or row[0] != row[0].strip():
            raise SnapshotError('Controladora WLAN invalida.')
        _identifier(row[1], required=True)
        _identifier(row[2], required=True)
        _identifier(row[4])
        if (not isinstance(row[3], str) or not row[3].strip() or len(row[3]) > 240 or '\x00' in row[3]
                or row[5] is not None and type(row[5]) is not bool
                or not isinstance(row[6], (list, tuple))
                or any(not isinstance(band, str) or not band.strip() or len(band) > 40 or '\x00' in band
                       for band in row[6])
                or row[8] != 'configuracao_unifi'):
            raise SnapshotError('Configuracao WLAN invalida.')
        if row[7] is not None and (not isinstance(row[7], datetime) or row[7].utcoffset() is None):
            raise SnapshotError('Coleta WLAN sem fuso.')
        if len(set(row[6])) != len(row[6]) or row[:3] in result:
            raise SnapshotError('Identidade ou bandas WLAN duplicadas. Nenhuma rede foi fundida.')
        result[row[:3]] = (*row[:6], tuple(row[6]), *row[7:])
    return result


def compare_rows(publication, controller_rows, site_rows, wlan_rows, marker_rows):
    controllers = {}
    for value in controller_rows:
        row = tuple(value)
        if (len(row) != 3 or any(not isinstance(item, str) or not item.strip() for item in row[:2])
                or type(row[2]) is not int or not 1 <= row[2] <= 65535 or row[0] in controllers):
            raise SnapshotError('Controladora SQL invalida.')
        controllers[row[0]] = row
    database_sites = _site_index(site_rows, sites=True)
    sites = {(publication.catalog.controller[0], site[0]): (publication.catalog.controller[0], *site[:4])
             for site in publication.catalog.sites}
    published, database = _index(publication.catalog.rows), _index(wlan_rows)
    markers = {}
    for value in marker_rows:
        row = tuple(value)
        if (len(row) != 5 or any(not isinstance(item, str) or not item for item in row[:3])
                or not isinstance(row[3], datetime) or row[3].utcoffset() is None
                or not isinstance(row[4], str) or not re.fullmatch('[0-9a-f]{64}', row[4])
                or row[:3] in markers):
            raise SnapshotError('Marcador WLAN invalido.')
        markers[row[:3]] = row[3:]
    counts = Counter({key: 0 for key in ('linhas_integralmente_iguais', 'publicacao_mais_nova',
                                       'banco_mais_novo', 'sem_horario_comparavel', 'conflito_na_mesma_coleta')})
    differences = Counter()
    for key in published.keys() & database.keys():
        left, right = published[key], database[key]
        changed = [field for i, field in enumerate(COLUMNS) if left[i] != right[i]]
        differences.update(changed)
        counts['linhas_integralmente_iguais'] += not changed
        if left[7] is None or right[7] is None:
            counts['sem_horario_comparavel'] += 1
        elif left[7] == right[7]:
            counts['conflito_na_mesma_coleta'] += bool(changed)
        elif left[7] > right[7]:
            counts['publicacao_mais_nova'] += 1
        else:
            counts['banco_mais_novo'] += 1
    parent_matches = sum(database_sites.get(key, ())[:5] == row for key, row in sites.items())
    matched = sum(markers.get(key) == (row[7], _row_digest(publication, row)) for key, row in published.items())
    controller_matches = controllers.get(publication.catalog.controller[0]) == publication.catalog.controller
    bound = sum(database_sites.get(row[:2], (None,) * 6)[3] is not None for row in database.values())
    return {
        'fonte': 'wlans_configuradas', 'sites_na_publicacao': len(sites),
        'sites_no_banco': len(database_sites), 'sites_com_cadastro_e_vinculo_iguais': parent_matches,
        'sites_publicados_ausentes_no_banco': len(sites.keys() - database_sites.keys()),
        'sites_publicados_com_cadastro_ou_vinculo_divergente': sum(
            database_sites[key][:5] != row for key, row in sites.items() if key in database_sites),
        'horario_de_ap_no_site_nao_usado_como_coleta_wlan': True,
        'sites_com_lista_wlan_confirmada_vazia': sum(
            not any(row[1] == key[1] for row in published.values()) for key in sites),
        'wlans_na_publicacao_confirmada': len(published), 'wlans_no_banco': len(database),
        'wlans_no_banco_sem_coleta_explicita': sum(row[7] is None for row in database.values()),
        'wlans_no_banco_com_regional': bound, 'wlans_no_banco_sem_regional': len(database) - bound,
        'wlans_no_banco_sem_site': sum(row[:2] not in database_sites for row in database.values()),
        'comparacao_wlans': {**counts, 'ausentes_no_banco': len(published.keys() - database.keys()),
                            'fora_da_publicacao_preservadas': len(database.keys() - published.keys()),
                            'divergencias_por_campo': dict(sorted(differences.items()))},
        'por_ativo_na_publicacao': dict(Counter('ativa' if row[5] is True else 'inativa' if row[5] is False
                                              else 'desconhecido' for row in published.values())),
        'por_ativo_no_banco': dict(Counter('ativa' if row[5] is True else 'inativa' if row[5] is False
                                         else 'desconhecido' for row in database.values())),
        'controladora_confere_com_publicacao': controller_matches,
        'marcadores_conferidos_com_publicacao': matched,
        'marcadores_pendentes_ou_divergentes': len(published) - matched,
        'conteudo_publicado_confere_com_sql': (controller_matches and parent_matches == len(sites)
                                             and matched == len(published)
                                             and counts['linhas_integralmente_iguais'] == len(published)),
        'publicacao_e_banco_capturados_atomicamente': False,
        'ausencia_na_publicacao_nao_significa_remocao': True,
        'configuracao_ativa_nao_comprova_transmissao_ou_disponibilidade': True,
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
        cursor.execute('SELECT ' + ','.join(COLUMNS) + ' FROM operacional.wlans_unifi')
        wlans = cursor.fetchall()
        cursor.execute('SELECT controladora_id,site_id,id_origem,coletado_em,conteudo_sha256 '
                       'FROM operacional.sincronizacoes_wlans')
        markers = cursor.fetchall()
    return compare_rows(publication, controllers, sites, wlans, markers)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication', type=Path, default=PUBLICATION_PATH)
    args = parser.parse_args(argv)
    report = {'modo': 'auditoria_wlans_configuradas_e_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
              'postgresql_acessado': False, 'coletor_executado': False, 'controladora_consultada': False,
              'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
              'identidades_ips_e_credenciais_exportados': False}
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        publication = load_wlan_publication(args.publication)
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
