"""Bounded, aggregate SQLite inventory. Never import an AlertAD store or worker."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
V1_TABLES = ('events', 'deliveries', 'collection_checkpoints', 'operational_occurrences',
             'event_identity_aliases', 'runtime_metadata', 'monitored_accounts',
             'authentication_events', 'authentication_state', 'account_alerts',
             'account_lockouts', 'lockout_history')
SPECS = {
    'v1': (0, (7,), V1_TABLES),
    'capture': (0x41445632, (3,), ('capture_events', 'capture_checkpoints', 'work_items',
                'queue_counters', 'capture_streams', 'coverage_gaps')),
    'effects': (0x41444532, (1, 2), ('metadata', 'exceptions', 'processed', 'quarantine',
                'accounts', 'window_entries', 'window_counts', 'alerts', 'outbox')),
    'directory': (0x41445432, (1, 2), ('scope', 'passwords', 'jobs', 'requests',
                'lockouts', 'lock_events', 'email_cycles', 'notices')),
    'commands': (0x41444332, (1,), ('worker', 'commands')),
}
STATES = ('pending', 'running', 'sent', 'failed', 'cancelled', 'completed', 'expired',
          'done', 'partial')
LIGHT_LIMIT = 1000


class AuditError(ValueError):
    pass


def local_file(path):
    path = Path(path)
    if not path.is_absolute() or str(path).startswith(('\\\\', '//')):
        raise AuditError('caminho_nao_local_absoluto')
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (0, 1, 4):
            raise AuditError('unidade_local_nao_confirmada')
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise AuditError('fonte_redirecionada')
    try:
        info = path.stat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise AuditError('fonte_nao_regular_ou_compartilhada')
    if info.st_size > 16 * 1024**3:
        raise AuditError('fonte_acima_limite_inspecao')
    return True


def authorize(tables):
    def check(action, first, second, database, trigger):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if first == 'sqlite_master' and second in ('name', 'type'):
                return sqlite3.SQLITE_OK
            if first in tables and (not second or second in ('status', 'done')):
                return sqlite3.SQLITE_OK
            if first == 'runtime_metadata' and second in ('key', 'value'):
                return sqlite3.SQLITE_OK
            if first == 'queue_counters' and second in ('lane', 'pending'):
                return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second == 'count':
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return check


def inspect(path, kind, *, seconds=2, light=False):
    result = {'presente': False, 'leitura_confirmada': False}
    stage = 'abrir_fonte'
    try:
        if not local_file(path):
            return result
        result['presente'] = True
        for suffix in ('-wal', '-shm', '-journal'):
            local_file(Path(str(path) + suffix))
        with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True,
                                    timeout=0.25)) as db:
            db.enable_load_extension(False)
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            deadline = monotonic() + seconds
            db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
            db.execute('BEGIN')
            stage = 'identidade_schema'
            app = db.execute('PRAGMA application_id').fetchone()[0]
            version = db.execute('PRAGMA user_version').fetchone()[0]
            expected_app, versions, required = SPECS[kind]
            result.update(versao_schema=version, identidade_banco_confere=app == expected_app)
            if app != expected_app or version not in versions:
                raise AuditError('identidade_ou_schema_nao_suportado')
            tables = set(required)
            if kind == 'effects' and version == 2:
                tables.update(('daily_counts', 'event_details', 'latest_activity'))
            if kind == 'directory' and version == 2:
                tables.add('query_audit')
            db.set_authorizer(authorize(tables))
            actual = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' LIMIT 257")}
            if len(actual) > 256:
                raise AuditError('schema_acima_limite_inspecao')
            if not tables <= actual:
                raise AuditError('tabelas_esperadas_ausentes')
            result['tabelas_adicionais_nao_inspecionadas'] = len(actual - tables - {'sqlite_sequence'})
            stage = 'contagens'
            result['contagem_limitada'] = light
            result['limite_por_tabela'] = LIGHT_LIMIT if light else None
            totals, limited = {}, []
            for table in sorted(tables):
                sql = ('SELECT count(*) FROM (SELECT 1 FROM "' + table +
                       f'" LIMIT {LIGHT_LIMIT + 1})') if light else 'SELECT count(*) FROM "' + table + '"'
                count = db.execute(sql).fetchone()[0]
                totals[table] = min(count, LIGHT_LIMIT) if light else count
                if light and count > LIGHT_LIMIT:
                    limited.append(table)
            result['registros_por_tabela'] = totals
            result['tabelas_acima_limite_contagem'] = limited
            stage = 'estados'
            status_table = {'v1': 'deliveries', 'effects': 'outbox',
                            'directory': 'jobs', 'commands': 'commands'}.get(kind)
            if status_table:
                counts = {}
                for state in STATES:
                    sql = ('SELECT count(*) FROM (SELECT 1 FROM "' + status_table +
                           f'" WHERE status=? LIMIT {LIGHT_LIMIT + 1})') if light else (
                           'SELECT count(*) FROM "' + status_table + '" WHERE status=?')
                    counts[state] = db.execute(sql, (state,)).fetchone()[0]
                placeholders = ','.join('?' for _ in STATES)
                unknown_sql = ('SELECT count(*) FROM (SELECT 1 FROM "' + status_table +
                               '" WHERE status IS NULL OR status NOT IN (' + placeholders + ')'
                               + (f' LIMIT {LIGHT_LIMIT + 1}' if light else '') + ')')
                counts['outros_ou_ausentes'] = db.execute(unknown_sql, STATES).fetchone()[0]
                result['estados_acima_limite_contagem'] = [key for key, count in counts.items()
                                                          if light and count > LIGHT_LIMIT]
                counts = {key: min(count, LIGHT_LIMIT) if light else count for key, count in counts.items()}
                result['estados_declarados'] = counts
            if kind == 'capture':
                stage = 'contadores_de_fila'
                # Read the producer's two counters; do not scan millions of work_items.
                counters = {}
                for lane in ('recent', 'recovery'):
                    row = db.execute('SELECT pending FROM queue_counters WHERE lane=? LIMIT 1',
                                     (lane,)).fetchone()
                    if not row or type(row[0]) is not int or row[0] < 0:
                        raise AuditError('contador_de_fila_invalido')
                    counters[lane] = row[0]
                result['pendencias_declaradas_nos_contadores'] = counters
                result['contadores_nao_recontados_na_fila'] = True
            if kind == 'v1':
                mode = db.execute("SELECT CASE WHEN value IN ('production','dry_run') THEN value "
                                  "ELSE 'nao_reconhecido' END FROM runtime_metadata "
                                  "WHERE key='database_mode' LIMIT 1").fetchone()
                result['modo_declarado'] = mode[0] if mode and mode[0] in ('production', 'dry_run') else 'nao_reconhecido'
            result['leitura_confirmada'] = True
            stage = 'encerrar_leitura'
            db.rollback()
    except AuditError as exc:
        result['codigo'] = str(exc)
    except sqlite3.Error as exc:
        result['leitura_confirmada'] = False
        result['etapa'] = stage
        primary = getattr(exc, 'sqlite_errorcode', 0) & 255
        result['codigo'] = {sqlite3.SQLITE_INTERRUPT: 'orcamento_de_leitura_excedido',
                            sqlite3.SQLITE_AUTH: 'consulta_nao_autorizada',
                            sqlite3.SQLITE_BUSY: 'banco_ocupado',
                            sqlite3.SQLITE_LOCKED: 'banco_bloqueado'}.get(primary, 'leitura_nao_confirmada')
    except (OSError, ValueError):
        result['leitura_confirmada'] = False
        result['etapa'] = stage
        result['codigo'] = 'leitura_nao_confirmada'
    return result


def load_config(path):
    if not local_file(path):
        return {}, False
    with Path(path).open('rb') as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise AuditError('configuracao_acima_limite')
    value = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(value, dict):
        raise AuditError('configuracao_invalida')
    return value, True


def audit(config_path, *, environ=None, v1_paths=(), v2_roots=(), defaults=True, light=False):
    env = os.environ if environ is None else environ
    config, present = load_config(config_path)
    sections = [config.get(key, {}) for key in ('alertad', 'alertad_v2')]
    if any(not isinstance(item, dict) for item in sections):
        raise AuditError('secao_configuracao_invalida')
    v1, v2 = sections
    flag1 = str(env.get('SENTINEL_ALERTAD_ENABLED', v1.get('enabled', False))).strip().casefold()
    flag2 = str(env.get('SENTINEL_ALERTAD_V2_ENABLED', v2.get('enabled', False))).casefold()
    if flag1 not in {'1', 'true', 'yes', 'on', 'sim', '0', 'false', 'no', 'off', 'nao', 'não', ''} or flag2 not in {'true', 'false', '1', '0', ''}:
        raise AuditError('indicador_habilitado_invalido')
    enabled1, enabled2 = flag1 in {'1', 'true', 'yes', 'on', 'sim'}, flag2 in {'true', '1'}
    paths1, roots2 = list(v1_paths), list(v2_roots)
    configured1 = env.get('SENTINEL_ALERTAD_SQLITE_PATH', v1.get('sqlite_path'))
    configured2 = env.get('SENTINEL_ALERTAD_V2_STATE_DIR', v2.get('state_dir'))
    if any(value is not None and not isinstance(value, str) for value in (configured1, configured2)):
        raise AuditError('caminho_configurado_invalido')
    if configured1:
        paths1.insert(0, str(configured1).strip())
    if configured2:
        roots2.insert(0, configured2)
    if (enabled1 and not configured1) or (enabled2 and not configured2):
        raise AuditError('caminho_configurado_ausente')
    if defaults and os.name == 'nt':
        paths1.append(r'C:\ProgramData\Sentinel\AlertAD\data\alertad.db')
        roots2.extend((r'C:\AlertAD-Test\v2-integrated', r'C:\AlertAD-Test\v2-state'))
    paths1, roots2 = list(dict.fromkeys(paths1)), list(dict.fromkeys(roots2))
    if len(paths1) + len(roots2) > 12:
        raise AuditError('candidatos_acima_limite')
    sources = []
    for kind, paths in (('v1', paths1), ('v2', roots2)):
        for index, path in enumerate(paths, 1):
            databases = {'v1': inspect(Path(path), 'v1', light=light)} if kind == 'v1' else {
                name: inspect(Path(path) / filename, name, light=light)
                for name, filename in (('capture', 'capture.db'), ('effects', 'effects.db'),
                                       ('directory', 'directory.db'), ('commands', 'web_commands/commands.db'))}
            sources.append({'versao': kind, 'candidato': index,
                            'declarado_na_configuracao_console': str(path) == str(configured1 if kind == 'v1' else configured2),
                            'bancos': databases})
    return {'modo': 'levantamento_alertad_v1_v2_somente_leitura',
            'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
            'configuracao_local_presente': present,
            'modo_leve_contagens_limitadas': light,
            'v1_habilitado_no_console': enabled1, 'v2_habilitado_no_console': enabled2,
            'fontes': sources,
            'bancos_presentes': sum(db['presente'] for source in sources for db in source['bancos'].values()),
            'leituras_dos_bancos_presentes_confirmadas': all(
                db['leitura_confirmada'] for source in sources for db in source['bancos'].values()
                if db['presente'] or 'codigo' in db),
            'ausencia_nao_comprova_migracao': True,
            'configuracao_efetiva_web_e_workers_comprovada': False,
            'snapshot_atomico_entre_bancos': False,
            'bookkeeping_sqlite_wal_shm_possivel': True,
            'workers_importados_ou_iniciados': False, 'ad_consultado': False,
            'alertas_enviados': False, 'postgresql_acessado': False,
            'arquivos_logicos_modificados': False, 'backend_alterado': False,
            'contas_payloads_bookmarks_tokens_caminhos_e_segredos_exportados': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', type=Path, default=ROOT / 'environment.json')
    parser.add_argument('--v1-database', action='append', default=[])
    parser.add_argument('--v2-state-dir', action='append', default=[])
    parser.add_argument('--light', action='store_true', help='Limita contagens sem aumentar o tempo de lock.')
    args = parser.parse_args()
    try:
        result = audit(args.environment, v1_paths=args.v1_database, v2_roots=args.v2_state_dir,
                       light=args.light)
    except (AuditError, OSError, ValueError):
        result = {'modo': 'levantamento_alertad_nao_confirmado',
                  'etapa': 'configuracao_local', 'backend_alterado': False,
                  'dados_sensiveis_exportados': False}
        print(json.dumps(result, ensure_ascii=True))
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result['leituras_dos_bancos_presentes_confirmadas'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
