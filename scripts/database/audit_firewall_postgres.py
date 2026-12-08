"""Read-only reconciliation of the firewall cache, SQL devices and license evidence."""

import argparse
from collections import Counter
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_firewall_cache import audit_payload
from services.operational_postgres import SnapshotError, _identity, connect_collector, prepare_snapshot


CACHE_PATH = ROOT / 'output/dashboard_firewalls_cache.json'
FIREWALL_FIELDS = (
    'codigo_regional', 'serial', 'nome', 'hostname', 'ip', 'modelo', 'firmware',
    'ultima_verificacao', 'status', 'status_disponibilidade', 'licencas_informadas',
)
LICENSE_FIELDS = (
    'serial', 'nome', 'tipo', 'status', 'origem', 'expiracao_em', 'expiracao_data',
    'dias_restantes_coletados', 'coletado_em', 'notificacao_critica', 'notificacao_expirada',
    'status_indisponivel', 'dados_anteriores', 'ultima_coleta_valida', 'status_ultima_coleta_valida',
)


def _index(rows, *, licenses=False):
    fields = LICENSE_FIELDS if licenses else FIREWALL_FIELDS
    indexed = {}
    for value in rows:
        row = tuple(value)
        if len(row) != len(fields):
            raise SnapshotError('Estrutura SQL invalida para auditoria.')
        key = row[:3] if licenses else (row[1],)
        identifiers = key[:2] if licenses else key
        if any(not isinstance(item, str) or not item.strip() or item != item.strip() for item in identifiers):
            raise SnapshotError('Identidade invalida para auditoria.')
        if licenses and row[2] is not None and (not isinstance(row[2], str) or not row[2].strip()):
            raise SnapshotError('Identidade de licenca invalida.')
        if key in indexed:
            raise SnapshotError('Identidade duplicada para auditoria.')
        for position in ((5, 8, 13) if licenses else (7,)):
            stamp = row[position]
            if stamp is not None and (not isinstance(stamp, datetime) or stamp.utcoffset() is None):
                raise SnapshotError('Instante SQL sem fuso confirmado.')
        for position in ((9, 10, 11, 12) if licenses else (10,)):
            if row[position] is not None and type(row[position]) is not bool:
                raise SnapshotError('Indicador SQL invalido.')
        if licenses:
            if type(row[12]) is not bool:
                raise SnapshotError('Indicador de dados anteriores invalido.')
            if row[6] is not None and type(row[6]) is not date:
                raise SnapshotError('Data de vencimento SQL invalida.')
            if row[7] is not None and type(row[7]) is not int:
                raise SnapshotError('Prazo SQL invalido.')
        indexed[key] = row
    return indexed


def _present(rows, *, licenses=False):
    active, historical = [], []
    for row in rows:
        if not row or type(row[-1]) is not bool:
            raise SnapshotError('Indicador de presenca SQL invalido.')
        (active if row[-1] else historical).append(row[:-1])
    # Validate all identities, including retained rows, without adopting them as current.
    _index(active + historical, licenses=licenses)
    return _index(active, licenses=licenses), len(historical)


def _compare(source, database, fields, observation):
    counts = Counter({name: 0 for name in (
        'linhas_integralmente_iguais', 'origem_mais_nova', 'banco_mais_novo',
        'sem_horario_comparavel', 'conflito_na_mesma_coleta',
    )})
    differences = Counter()
    for key in source.keys() & database.keys():
        left, right = source[key], database[key]
        changed = [index for index in range(len(fields)) if left[index] != right[index]]
        differences.update(fields[index] for index in changed)
        counts['linhas_integralmente_iguais'] += not changed
        if left[observation] is None or right[observation] is None:
            counts['sem_horario_comparavel'] += 1
        elif left[observation] == right[observation]:
            counts['conflito_na_mesma_coleta'] += bool(changed)
        elif left[observation] > right[observation]:
            counts['origem_mais_nova'] += 1
        else:
            counts['banco_mais_novo'] += 1
    return {
        **counts, 'ausentes_no_banco': len(source.keys() - database.keys()),
        'extras_no_banco': len(database.keys() - source.keys()),
        'divergencias_por_campo': dict(sorted(differences.items())),
        'conteudo_integral_confere': source == database,
    }


def compare_rows(snapshot, firewall_rows, license_rows, marker):
    source = _index([row[:11] for row in snapshot.firewalls])
    source_licenses = _index([
        (row[1], *license) for row in snapshot.firewalls for license in row[11]
    ], licenses=True)
    database, historical = _present(firewall_rows)
    licenses, historical_licenses = _present(license_rows, licenses=True)
    if marker is not None and (
            len(marker) != 2 or not isinstance(marker[0], datetime) or marker[0].utcoffset() is None
            or not isinstance(marker[1], str) or not re.fullmatch('[0-9a-f]{64}', marker[1])):
        raise SnapshotError('Marcador SQL invalido.')
    firewalls = _compare(source, database, FIREWALL_FIELDS, 7)
    licensing = _compare(source_licenses, licenses, LICENSE_FIELDS, 8)
    present_licenses = Counter(row[0] for row in licenses.values())
    return {
        'firewalls_no_cache': len(source), 'firewalls_presentes_no_banco': len(database),
        'licencas_no_cache': len(source_licenses), 'licencas_presentes_no_banco': len(licenses),
        'firewalls_historicos_preservados': historical, 'licencas_historicas_preservadas': historical_licenses,
        'firewalls_com_firmware_no_cache': sum(row[6] is not None for row in source.values()),
        'vinculos_regionais_divergentes': sum(source[key][0] != database[key][0] for key in source.keys() & database.keys()),
        'licencas_com_dados_anteriores_no_cache': sum(row[12] for row in source_licenses.values()),
        'licencas_sem_coleta_conhecida_no_cache': sum(row[8] is None for row in source_licenses.values()),
        'licencas_sem_vencimento_conhecido_no_cache': sum(row[5] is None and row[6] is None for row in source_licenses.values()),
        'licencas_presentes_sem_firewall_presente': sum(row[0] not in {key[0] for key in database} for row in licenses.values()),
        'indicador_licencas_informadas_divergente_no_banco': sum(
            row[10] != bool(present_licenses[row[1]]) for row in database.values()),
        'comparacao_firewalls': firewalls, 'comparacao_licencas': licensing,
        'marcador_confere_com_cache': bool(marker and marker == (snapshot.published_at, snapshot.digest)),
        'conteudo_integral_confere': firewalls['conteudo_integral_confere'] and licensing['conteudo_integral_confere'],
        'cache_e_banco_capturados_atomicamente': False,
    }


def inspect_rows(connection, snapshot):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute("SELECT coleta_publicada_em,conteudo_sha256 FROM operacional.sincronizacoes WHERE fonte='firewalls'")
        marker = cursor.fetchone()
        fields = ','.join('host(ip)' if name == 'ip' else name for name in FIREWALL_FIELDS)
        cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.firewalls')
        firewalls = cursor.fetchall()
        fields = ','.join('f.serial' if name == 'serial' else f'l.{name}' for name in LICENSE_FIELDS)
        cursor.execute(f'''SELECT {fields},l.presente_no_snapshot FROM operacional.licencas_firewall l
            JOIN operacional.firewalls f ON f.id=l.firewall_id''')
        licenses = cursor.fetchall()
    return compare_rows(snapshot, firewalls, licenses, marker)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=CACHE_PATH)
    args = parser.parse_args(argv)
    report = {
        'modo': 'auditoria_firewalls_licencas_e_postgresql_somente_leitura',
        'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
        'postgresql_acessado': False, 'coletor_executado': False, 'equipamentos_consultados': False,
        'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        payload = json.loads(args.cache.read_text(encoding='utf-8-sig'))
        source_report = audit_payload(payload)
        snapshot = prepare_snapshot(payload)
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            report.update(inspect_rows(connection, snapshot))
        report.update(conferencia_cache=source_report, coleta_publicada_em=snapshot.published_at.isoformat())
    except Exception:
        print(json.dumps({**report, 'erro': 'Cache ou consulta SQL indisponivel; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
