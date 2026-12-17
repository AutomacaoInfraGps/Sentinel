"""Audit native firmware inventory only; no scheduler, jobs, cache or PostgreSQL."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_switch_firmware_sources import COLUMNS, MAX_ROWS, read_inventory
from scripts.database.audit_ap_sources import _time_kind

DATABASE_PATH = ROOT / 'data/switch_updates/scheduled_updates.sqlite3'
KNOWN_SOURCES = {'webui', 'bulk_webui', 'snmp', 'ssh', 'manual'}


def summarize(records, *, now=None):
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError()
    if not isinstance(records, list) or not 0 < len(records) <= MAX_ROWS:
        raise ValueError()
    issues, dates, origins, hosts = Counter(), Counter(), Counter(), Counter()
    filled = Counter({key: 0 for key in COLUMNS})
    external_spaces = 0
    for record in records:
        if not isinstance(record, dict) or set(record) != set(COLUMNS):
            issues['estrutura_registro'] += 1
            continue
        for key in COLUMNS:
            value = record[key]
            if not isinstance(value, str) or len(value) > 4000 or '\x00' in value:
                issues['campo_textual_invalido'] += 1
                continue
            filled[key] += bool(value.strip())
            external_spaces += value != value.strip()
        host = record['host']
        if isinstance(host, str) and host.strip():
            hosts[host] += 1
        else:
            issues['host_ausente'] += 1
        if not isinstance(record['current_version'], str) or not record['current_version'].strip():
            issues['versao_ausente'] += 1
        at = record['checked_at_utc']
        kind = _time_kind(at)
        dates[kind] += 1
        if kind != 'com_fuso':
            issues['consulta_sem_instante_com_fuso'] += 1
        else:
            try:
                if datetime.fromisoformat(at.replace('Z', '+00:00')) > now:
                    issues['consulta_declarada_futura'] += 1
            except (ValueError, TypeError, OverflowError):
                issues['consulta_invalida'] += 1
        origin = record['source']
        origins[origin if isinstance(origin, str) and origin in KNOWN_SOURCES else 'ausente_ou_outro'] += 1
    repeated = sum(count - 1 for count in hosts.values() if count > 1)
    if repeated:
        issues['host_repetido'] += repeated
    report = {
        'modo': 'simulacao_inventario_firmware_switches_sem_postgresql',
        'registros': len(records), 'campos_preenchidos': dict(filled),
        'horarios_consulta': dict(dates), 'por_origem_declarada': dict(origins),
        'campos_com_espacos_externos_preservados': external_spaces,
        'problemas_de_validacao': dict(issues),
        'validacao_completa_confirmada': not issues,
        'escopo': 'oito_colunas_inventario_firmware',
        'identidade': 'host_textual_exato_da_origem',
        'host_nao_equivale_a_id_zabbix': True,
        'identidades_normalizadas_ou_fundidas': False,
        'datas_convertidas_ou_inferidas': False,
        'consulta_nao_comprova_atualizacao_executada': True,
        'inventario_nao_comprova_saude_ou_status_de_rede': True,
        'vinculos_com_switches_ou_regionais_validados': False,
        'cache_json_lido': False, 'postgresql_acessado': False,
        'cofre_acessado': False, 'agendador_importado': False,
        'tabelas_de_jobs_consultadas': False, 'jobs_modificados': False,
        'equipamentos_consultados': False, 'arquivos_logicos_modificados': False,
        'sqlite_pode_utilizar_bookkeeping_wal_shm': True,
        'backend_alterado': False,
        'hosts_nomes_ips_modelos_versoes_e_segredos_exportados': False,
    }
    if not issues:
        # SQLite SELECT order has no meaning. Only the digest sorts by exact host;
        # values and the caller's records are never rewritten or merged.
        canonical = {'version': 1, 'columns': COLUMNS,
                     'records': sorted(records, key=lambda row: row['host'])}
        report['digest_carga'] = hashlib.sha256(json.dumps(canonical, sort_keys=True,
            ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    return report


def audit(path=DATABASE_PATH):
    records, status = read_inventory(path)
    if records is None:
        raise ValueError()
    report = summarize(records)
    if not report['validacao_completa_confirmada']:
        return report
    again, _ = read_inventory(path)
    if again is None or summarize(again).get('digest_carga') != report['digest_carga']:
        raise ValueError()
    return {**report, 'sqlite_aberto_somente_leitura': status['banco_aberto'],
            'conteudo_estavel_entre_leituras': True,
            'duas_leituras_nao_sao_snapshot_atomico_continuo': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=DATABASE_PATH)
    args = parser.parse_args(argv)
    try:
        report = audit(args.database)
    except Exception:
        print(json.dumps({'modo': 'simulacao_firmware_nao_confirmada',
            'etapa': 'leitura_inventario_sqlite', 'validacao_completa_confirmada': False,
            'postgresql_acessado': False, 'tabelas_de_jobs_consultadas': False,
            'backend_alterado': False, 'dados_sensiveis_exportados': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report['validacao_completa_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
