"""Read-only planning audit of firmware jobs, attempts and drafts. Never initializes the scheduler."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[2]
DATABASE = ROOT / 'data/switch_updates/scheduled_updates.sqlite3'
MAX_DATES = 100000
FIELDS = {
    'scheduled_updates': tuple(('id owner created_at_utc scheduled_at_utc timezone_name status url host '
        'username credential_blob firmware_path original_name firmware_sha256 expected_model expected_version '
        'current_version_at_creation confirmed_decision stage percent message error started_at_utc '
        'finished_at_utc log_relative_path result_code attempt_count max_attempts switch_name regional '
        'ip_address is_core scheduled_day_brasilia').split()),
    'switch_update_attempts': tuple(('id schedule_id attempt_number started_at_utc finished_at_utc '
                                   'status result_code message log_relative_path').split()),
    'firmware_drafts': tuple(('id owner created_at_utc expires_at_utc url host firmware_path original_name '
        'firmware_sha256 expected_model expected_version current_model current_version decision').split()),
}
DATE_FIELDS = {
    'scheduled_updates': ('created_at_utc', 'scheduled_at_utc', 'started_at_utc', 'finished_at_utc'),
    'switch_update_attempts': ('started_at_utc', 'finished_at_utc'),
    'firmware_drafts': ('created_at_utc', 'expires_at_utc'),
}
READ_FIELDS = {
    'scheduled_updates': {'id', 'status', 'credential_blob', 'attempt_count', 'max_attempts',
                          *DATE_FIELDS['scheduled_updates']},
    'switch_update_attempts': {'schedule_id', 'status', *DATE_FIELDS['switch_update_attempts']},
    'firmware_drafts': set(DATE_FIELDS['firmware_drafts']),
}
STATUSES = frozenset({'scheduled', 'running', 'needs_review', 'completed', 'failed', 'cancelled', 'reviewed'})


def authorize(action, first, second, database, trigger):
    if action == sqlite3.SQLITE_READ:
        allowed = (first == 'sqlite_master' and second in ('name', 'type')) or (
            first in READ_FIELDS and (not second or second in READ_FIELDS[first]))
        return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA:
        return sqlite3.SQLITE_OK if first == 'table_info' and second in FIELDS else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if second in ('count', 'sum', 'coalesce', 'length') else sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION) else sqlite3.SQLITE_DENY


def time_kind(value):
    if value is None or value == '':
        return 'ausente'
    if not isinstance(value, str) or len(value) > 100:
        return 'invalido'
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        # Date-only values are not scheduler instants.
        if len(value) <= 10:
            return 'invalido'
        return 'com_fuso' if parsed.utcoffset() is not None else 'sem_fuso'
    except ValueError:
        return 'invalido'


def schema_report(connection):
    objects = dict(connection.execute(
        "SELECT name,type FROM sqlite_master WHERE name IN ('scheduled_updates','switch_update_attempts','firmware_drafts')"))
    report = {}
    for table, expected in FIELDS.items():
        if objects.get(table) != 'table':
            report[table] = {'tabela_confirmada': False, 'schema_compativel': False}
            continue
        columns = {row[1] for row in connection.execute('PRAGMA table_info(' + table + ')')}
        report[table] = {'tabela_confirmada': True, 'schema_compativel': columns == set(expected),
                         'colunas_ausentes': len(set(expected) - columns),
                         'colunas_desconhecidas': len(columns - set(expected))}
    return report


def statuses(connection, table):
    counts = Counter()
    for status, count in connection.execute('SELECT status,count(*) FROM ' + table + ' GROUP BY status'):
        counts[status if status in STATUSES else 'outro_ou_ausente'] += count
    return dict(counts)


def dates(connection, table):
    fields = DATE_FIELDS[table]
    rows = connection.execute('SELECT ' + ','.join(fields) + ' FROM ' + table + ' LIMIT ?', (MAX_DATES + 1,)).fetchall()
    complete = len(rows) <= MAX_DATES
    counters = {field: Counter() for field in fields}
    for row in rows[:MAX_DATES]:
        for field, value in zip(fields, row):
            counters[field][time_kind(value)] += 1
    return {'conferencia_datas_completa': complete,
            'datas_por_formato': {field: dict(counts) for field, counts in counters.items()}}


def audit_database(path=DATABASE):
    report = {'modo': 'auditoria_planejamento_agendamentos_firmware_somente_leitura',
              'auditoria_confirmada': False, 'sqlite_aberto_somente_leitura': False,
              'schema_compativel': False, 'scheduler_importado': False,
              'jobs_executados_ou_alterados': False, 'cofre_acessado': False,
              'conteudo_dos_blobs_retornado_ao_python': False,
              'nomes_usuarios_hosts_urls_caminhos_mensagens_e_segredos_exportados': False,
              'inventario_firmware_consultado': False, 'postgresql_acessado': False,
              'equipamentos_consultados': False, 'backend_alterado': False,
              'validacao_integral_para_migracao_afirmada': False,
              'worker_nao_pausado': True,
              'contagem_zero_running_nao_autoriza_corte_sozinha': True,
              'sqlite_pode_utilizar_bookkeeping_wal_shm': True}
    path = Path(path)
    try:
        if not path.is_file():
            report['diagnostico'] = 'arquivo_ausente'
            return report
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&cache=private', uri=True, timeout=2)) as db:
            db.execute('PRAGMA query_only=ON')
            db.set_authorizer(authorize)
            db.execute('BEGIN')
            report['sqlite_aberto_somente_leitura'] = True
            report['tabelas'] = schema_report(db)
            report['schema_compativel'] = all(item['schema_compativel'] for item in report['tabelas'].values())
            if not report['schema_compativel']:
                report['diagnostico'] = 'schema_exige_revisao'
                return report
            for table in FIELDS:
                target = report['tabelas'][table]
                target['registros'] = db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                target.update(dates(db, table))
                if table != 'firmware_drafts':
                    target['por_status_declarado'] = statuses(db, table)
            counts = db.execute('''SELECT
                count(*) FILTER (WHERE credential_blob IS NOT NULL),
                count(*) FILTER (WHERE credential_blob IS NOT NULL AND length(credential_blob)>0),
                count(*) FILTER (WHERE credential_blob IS NOT NULL AND status IN ('completed','failed','cancelled','reviewed')),
                count(*) FILTER (WHERE attempt_count<0 OR max_attempts NOT BETWEEN 1 AND 5 OR attempt_count>max_attempts)
                FROM scheduled_updates''').fetchone()
            report.update(jobs_com_blob_dpapi=counts[0], jobs_com_blob_dpapi_nao_vazio=counts[1],
                          jobs_finais_com_blob_retido=counts[2], jobs_com_limites_tentativas_inconsistentes=counts[3])
            report['tentativas_sem_agendamento'] = db.execute('''SELECT count(*)
                FROM switch_update_attempts a LEFT JOIN scheduled_updates s ON s.id=a.schedule_id
                WHERE s.id IS NULL''').fetchone()[0]
            jobs = report['tabelas']['scheduled_updates']['por_status_declarado']
            report['jobs_em_execucao'] = jobs.get('running', 0)
            report['jobs_agendados'] = jobs.get('scheduled', 0)
            report['jobs_aguardando_revisao'] = jobs.get('needs_review', 0)
            report['auditoria_confirmada'] = True
    except (OSError, sqlite3.Error, ValueError):
        report['diagnostico'] = 'leitura_nao_confirmada'
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=DATABASE)
    args = parser.parse_args(argv)
    report = audit_database(args.database)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report['auditoria_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
