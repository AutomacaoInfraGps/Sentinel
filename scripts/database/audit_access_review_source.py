"""Read-only aggregate inventory of Access Review SQLite sources; no application imports."""

import argparse
from contextlib import closing
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import stat
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = ROOT / 'instance/access_review'
MAX_ROWS = 100000
MAX_BYTES = 512 * 1024**2
MAX_PAYLOAD = 16 * 1024**2
SPECS = {
    'fila': ('queue.sqlite3', 'jobs', (
        ('id', 'TEXT', 0, 1), ('created', 'REAL', 1, 0), ('state', 'TEXT', 1, 0), ('payload', 'TEXT', 1, 0))),
    'execucoes': ('executions.sqlite3', 'audit_execution', (
        ('execution_id', 'TEXT', 0, 1), ('occurred_at', 'TEXT', 1, 0), ('status', 'TEXT', 1, 0),
        ('payload_json', 'TEXT', 1, 0), ('created_at', 'TEXT', 1, 0))),
}
FUNCTIONS = {'count', 'sum', 'max', 'coalesce', 'length', 'typeof', 'json_valid', 'json_type', 'json_extract'}


class SourceError(RuntimeError):
    pass


def regular_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise SourceError('fonte_invalida')
    for item in (path, *path.parents):
        if getattr(item.lstat(), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400) or item.is_symlink():
            raise SourceError('fonte_redirecionada')
    return True


def authorizer(table, columns):
    def authorize(action, first, second, database, trigger):
        if action == sqlite3.SQLITE_READ:
            if first == table and (not second or second in columns):
                return sqlite3.SQLITE_OK
            if first == 'sqlite_master' and second in ('name', 'type'):
                return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA and first == 'table_info' and second == table:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second in FUNCTIONS:
            return sqlite3.SQLITE_OK
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return authorize


def count_where(db, table, condition):
    return db.execute('SELECT count(*) FROM ' + table + ' WHERE ' + condition).fetchone()[0]


def json_count(db, table, column, expression):
    # All identifiers/expressions are fixed application-owned strings. Guard
    # every JSON access against malformed input; never return payloads to Python.
    condition = (f"CASE WHEN typeof({column})='text' AND length(CAST({column} AS BLOB))<={MAX_PAYLOAD} "
                 f"THEN CASE WHEN json_valid({column}) THEN CASE WHEN json_type({column})='object' "
                 f"THEN ({expression}) ELSE 0 END ELSE 0 END ELSE 0 END")
    return count_where(db, table, condition)


def date_formats(db, table):
    result = {'occurred_at': Counter(), 'created_at': Counter()}
    cursor = db.execute('SELECT occurred_at,created_at FROM ' + table)
    while True:
        rows = cursor.fetchmany(500)
        if not rows:
            break
        for values in rows:
            for key, value in zip(result, values):
                kind = 'invalido'
                if isinstance(value, str) and len(value) <= 128:
                    try:
                        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                        if len(value) > 10:
                            kind = 'com_fuso' if parsed.utcoffset() is not None else 'sem_fuso'
                    except ValueError:
                        pass
                result[key][kind] += 1
    return {key: dict(counts) for key, counts in result.items()}


def inspect(root, name):
    filename, table, expected = SPECS[name]
    path = Path(root) / filename
    report = {'presente': False, 'leitura_confirmada': False}
    try:
        if not regular_file(path):
            report.update(leitura_confirmada=True, ausencia_nao_e_fonte_vazia_confirmada=True)
            return report
        report['presente'] = True
        size = path.stat().st_size
        for suffix in ('-wal', '-shm'):
            sidecar = Path(str(path) + suffix)
            if regular_file(sidecar):
                size += sidecar.stat().st_size
        if size > MAX_BYTES:
            raise SourceError('limite_leitura')
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&cache=private', uri=True, timeout=2)) as db:
            db.execute('PRAGMA query_only=ON')
            db.set_authorizer(authorizer(table, {col[0] for col in expected}))
            deadline = monotonic() + 10
            db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
            db.execute('BEGIN')
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            report['tabelas_adicionais_nao_auditadas'] = sum(value[0] != table and not value[0].startswith('sqlite_') for value in tables)
            columns = db.execute('PRAGMA table_info(' + table + ')').fetchall()
            actual = tuple((row[1], row[2].upper(), row[3], row[5]) for row in columns)
            report['schema_compativel'] = actual == expected
            if actual != expected:
                raise SourceError('schema_incompativel')
            total = db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
            report['registros'] = total
            if total > MAX_ROWS:
                raise SourceError('limite_leitura')
            state_column = 'state' if name == 'fila' else 'status'
            states = ('queued', 'running', 'completed', 'failed') if name == 'fila' else ('SUCESSO', 'FALHA')
            counts = {value: count_where(db, table, state_column + "='" + value + "'") for value in states}
            counts['outros'] = total - sum(counts.values())
            report['estados_declarados'] = counts
            payload = 'payload' if name == 'fila' else 'payload_json'
            report['payloads_acima_limite_inspecao'] = count_where(db, table, f'length(CAST({payload} AS BLOB))>{MAX_PAYLOAD}')
            try:
                db.execute("SELECT json_valid('{}')").fetchone()
            except sqlite3.OperationalError:
                raise SourceError('funcoes_json_indisponiveis') from None
            objects = json_count(db, table, payload, '1')
            report['payloads_json_objeto'] = objects
            report['payloads_invalidos_ou_nao_inspecionados'] = total - objects
            key = 'id' if name == 'fila' else 'execucao_id'
            identity = 'id' if name == 'fila' else 'execution_id'
            report['identidade_json_confere_com_coluna'] = json_count(db, table, payload,
                f"json_type({payload},'$.{key}')='text' AND json_extract({payload},'$.{key}')={identity}")
            report['status_json_confere_com_coluna'] = json_count(db, table, payload,
                f"json_type({payload},'$.status')='text' AND json_extract({payload},'$.status')={state_column}")
            prefix = '$.meta.attribution.trigger' if name == 'fila' else '$.resumo.attribution.trigger'
            origins = {value: json_count(db, table, payload, f"json_extract({payload},'{prefix}')='{value}'")
                       for value in ('manual', 'monthly')}
            origins['ausente_ou_outro'] = total - sum(origins.values())
            report['origem_declarada'] = origins
            if name == 'fila':
                report['jobs_ativos_declarados'] = counts['queued'] + counts['running']
                report['datas_created_validas_epoch'] = count_where(db, table,
                    "typeof(created) IN ('integer','real') AND created>=0 AND created<=253402300799")
                report['created_json_confere_com_coluna'] = json_count(db, table, payload,
                    f"json_type({payload},'$.created_at') IN ('integer','real') AND json_extract({payload},'$.created_at')=created")
                report['metadados_executor_externo'] = {
                    'automate': json_count(db, table, payload, f"json_type({payload},'$.meta._automate')='object'"),
                    'processo_externo': json_count(db, table, payload, f"json_type({payload},'$.meta._external_process')='object'")}
            else:
                report['formatos_datas_colunas'] = date_formats(db, table)
            report['leitura_confirmada'] = True
    except Exception as error:
        report.update(leitura_confirmada=False,
            diagnostico=str(error) if isinstance(error, SourceError) else 'leitura_nao_confirmada')
    return report


def audit(root=DATA_ROOT):
    sources = {name: inspect(root, name) for name in SPECS}
    return {'modo': 'levantamento_fila_e_execucoes_revisao_acessos_somente_leitura',
            'auditoria_confirmada': all(item['leitura_confirmada'] for item in sources.values()),
            'fontes': sources, 'base_padrao_declarada_no_codigo': Path(root) == DATA_ROOT,
            'fontes_ausentes_nao_equivalem_a_migracao_concluida': True,
            'snapshot_atomico_entre_fontes': False, 'vinculos_entre_fontes_validados': False,
            'conteudo_integral_dos_payloads_validado': False, 'processos_externos_consultados': False,
            'bookkeeping_sqlite_wal_shm_possivel': True, 'datas_convertidas_ou_inferidas': False,
            'documentos_e_manifests_lidos': False, 'configuracao_efetiva_do_executor_validada': False,
            'cofre_acessado': False, 'aplicativo_importado': False, 'postgresql_acessado': False,
            'jobs_executados': False, 'equipamentos_consultados': False,
            'arquivos_logicos_modificados': False, 'backend_alterado': False,
            'ids_autores_contas_caminhos_mensagens_documentos_e_segredos_exportados': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=DATA_ROOT)
    args = parser.parse_args(argv)
    report = audit(args.root)
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0 if report['auditoria_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
