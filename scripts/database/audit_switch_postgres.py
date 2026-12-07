"""Compare a captured switch publication with SQL rows; no writes or collectors."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.operational_postgres import SnapshotError, _identity, connect_collector
from services.operational_switch_postgres import PUBLICATION_PATH, load_switch_publication
from scripts.database.import_switch_catalog import SOURCE


COLUMNS = (
    'tipo_origem', 'id_origem', 'nome', 'zabbix_host', 'zabbix_nome',
    'codigo_regional', 'regional_origem', 'vinculo_regional', 'endereco', 'ip',
    'modelo', 'modelo_origem', 'localizacao', 'is_core', 'core_origem', 'status',
    'ultima_verificacao', 'em_manutencao', 'maintenance_status', 'maintenance_type',
    'maintenance_id', 'maintenance_scope', 'alertas_ativos',
)
OBSERVATION = (15, 16, 17, 18, 19, 20, 21, 22)
STATE_FIELDS = (15, 17, 18, 19, 20, 21, 22)


def _index(rows):
    indexed = {}
    for row in rows:
        if len(row) != len(COLUMNS) or row[0] not in {'local', 'zabbix'} or not row[1]:
            raise SnapshotError('Estrutura de switches invalida para auditoria.')
        if row[16] is not None and (not isinstance(row[16], datetime) or row[16].utcoffset() is None):
            raise SnapshotError('Observacao de switches sem fuso confirmado.')
        key = row[:2]
        if key in indexed:
            raise SnapshotError('Identidades de switches duplicadas na auditoria.')
        indexed[key] = tuple(row)
    return indexed


def compare_rows(snapshot, database_rows, marker):
    source = _index(snapshot.rows)
    present, historical = [], 0
    for row in database_rows:
        if len(row) != len(COLUMNS) + 1 or type(row[-1]) is not bool:
            raise SnapshotError('Indicador de presenca SQL invalido.')
        if row[-1]:
            present.append(row[:-1])
        else:
            historical += 1
    database = _index(present)
    shared = source.keys() & database.keys()
    counts = Counter({key: 0 for key in (
        'linhas_integralmente_iguais', 'mesma_tentativa_e_evidencia',
        'publicacao_mais_nova', 'banco_mais_novo', 'sem_data_comparavel',
        'conflito_na_mesma_tentativa', 'status_manutencao_e_alertas_iguais',
        'status_manutencao_ou_alertas_divergentes', 'vinculos_divergentes',
        'cadastro_divergente',
    )})
    differences = Counter()
    delay = 0.0
    for key in shared:
        local, sql = source[key], database[key]
        differing = {i for i in range(len(COLUMNS)) if local[i] != sql[i]}
        differences.update(COLUMNS[i] for i in differing)
        counts['linhas_integralmente_iguais'] += not differing
        counts['vinculos_divergentes'] += bool(differing & {5, 6, 7})
        counts['cadastro_divergente'] += bool(differing - set(OBSERVATION))
        same_state = not differing.intersection(STATE_FIELDS)
        counts['status_manutencao_e_alertas_iguais'] += same_state
        counts['status_manutencao_ou_alertas_divergentes'] += not same_state
        if local[16] is None or sql[16] is None:
            counts['sem_data_comparavel'] += 1
        elif local[16] == sql[16]:
            same_evidence = not differing.intersection(OBSERVATION)
            counts['mesma_tentativa_e_evidencia'] += same_evidence
            counts['conflito_na_mesma_tentativa'] += not same_evidence
        elif local[16] > sql[16]:
            counts['publicacao_mais_nova'] += 1
            delay = max(delay, (local[16] - sql[16]).total_seconds())
        else:
            counts['banco_mais_novo'] += 1
    missing, extra = len(source.keys() - database.keys()), len(database.keys() - source.keys())
    marker_matches = bool(marker and marker[0] == snapshot.published_at and marker[1] == snapshot.digest)
    return {
        'switches_na_publicacao': len(source), 'switches_presentes_no_banco': len(database),
        'registros_historicos_preservados': historical,
        'inventario_completo': snapshot.full_inventory,
        'vinculos_na_publicacao': dict(Counter(row[7] for row in source.values())),
        'sem_vinculo_no_banco': sum(row[5] is None for row in database.values()),
        'por_status_na_publicacao': dict(Counter(row[15] for row in source.values())),
        'por_status_no_banco': dict(Counter(row[15] for row in database.values())),
        'grupos_de_ip_repetido_no_banco_sem_fusao': sum(
            count > 1 for count in Counter(row[9] for row in database.values() if row[9]).values()),
        'comparacao': dict(counts), 'divergencias_por_campo': dict(sorted(differences.items())),
        'ausentes_no_banco': missing, 'presentes_fora_da_publicacao': extra,
        'defasagem_maxima_banco_para_publicacao_segundos': round(delay, 3),
        'marcador_confere_com_publicacao': marker_matches,
        'conteudo_integral_confere': not missing and not extra and counts['linhas_integralmente_iguais'] == len(source),
        'sem_divergencias_estruturais_ou_conflitos': not (
            missing or (extra and snapshot.full_inventory) or counts['cadastro_divergente']
            or counts['conflito_na_mesma_tentativa']),
        'publicacao_e_banco_capturados_atomicamente': False,
    }


def inspect_rows(connection, snapshot):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('''SELECT publicado_em,conteudo_sha256
            FROM operacional.sincronizacoes_switches WHERE fonte=%s''', (SOURCE,))
        marker = cursor.fetchone()
        # host(inet) avoids comparing IPv4 /32 or IPv6 /128 suffixes with source IPs.
        fields = ','.join('host(ip)' if name == 'ip' else name for name in COLUMNS)
        cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.switches WHERE fonte=%s', (SOURCE,))
        rows = cursor.fetchall()
    return compare_rows(snapshot, rows, marker)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication', type=Path, default=PUBLICATION_PATH)
    args = parser.parse_args(argv)
    report = {
        'modo': 'auditoria_publicacao_switches_e_postgresql_somente_leitura',
        'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
        'postgresql_acessado': False, 'coletor_executado': False,
        'zabbix_consultado': False, 'jobs_executados': False,
        'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        snapshot = load_switch_publication(args.publication)
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            result = inspect_rows(connection, snapshot)
        report.update(result)
    except Exception:
        print(json.dumps({**report, 'erro': 'Publicacao ou consulta SQL indisponivel; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
