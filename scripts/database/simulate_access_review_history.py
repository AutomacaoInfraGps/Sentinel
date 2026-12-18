"""Prepare closed Access Review history in memory. No SQL, application or executor imports."""

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_access_review_source as source
from services.access_review_history_repository import (
    AccessReviewHistoryError, MAX_ROWS, MAX_PAYLOAD_BYTES, MAX_TOTAL_BYTES, validate, public_digest, parse_payload,
)


@dataclass(frozen=True, repr=False)
class PreparedHistory:
    payload: dict = field(repr=False)
    source_fingerprint: str = field(repr=False)

    def summary(self):
        jobs, executions = self.payload['jobs'], self.payload['executions']
        job_ids = {row['id'] for row in jobs}
        origins, external = Counter(), 0
        for row in jobs:
            meta = parse_payload(row['payload']).get('meta') or {}
            attribution = meta.get('attribution') or {}
            trigger = attribution.get('trigger')
            origins[trigger if trigger in ('manual', 'monthly') else 'ausente_ou_outro'] += 1
            external += isinstance(meta.get('_automate'), dict)
        exact_links = sum(row['execution_id'] in job_ids for row in executions)
        return {'modo': 'simulacao_historico_revisao_acessos_sem_postgresql',
            'validacao_completa_confirmada': True,
            'jobs': len(jobs), 'execucoes': len(executions),
            'estados_jobs': dict(Counter(row['state'] for row in jobs)),
            'estados_execucoes': dict(Counter(row['status'] for row in executions)),
            'origens_jobs_declaradas': dict(origins), 'jobs_com_metadados_automate': external,
            'execucoes_com_job_por_id_exato': exact_links,
            'execucoes_sem_job_por_id_exato': len(executions) - exact_links,
            'vinculos_nao_normalizados_ou_inferidos': True,
            'digest_carga': public_digest(self.payload),
            'digest_limitado_a_identidades_ordem_estados_e_datas': True,
            'payloads_textuais_integrais_preservados': True, 'ordem_de_admissao_e_listas_preservada': True,
            'datas_convertidas_ou_inferidas': False, 'trabalho_concluido_nao_equivale_a_revisao_aprovada': True,
            'marcadores_de_acesso_bloqueantes_encontrados': False,
            'varredura_de_marcadores_nao_prova_ausencia_de_segredo_em_texto_arbitrario': True,
            'snapshot_atomico_entre_fontes': False, 'segunda_leitura_integral_confere': True,
            'postgresql_acessado': False, 'schema_sql_aplicado': False, 'backend_alterado': False,
            'cofre_acessado': False, 'aplicativo_importado': False, 'jobs_executados': False,
            'automate_acionado': False, 'documentos_e_manifests_lidos': False,
            'arquivos_logicos_modificados': False, 'bookkeeping_sqlite_wal_shm_possivel': True,
            'ids_autores_contas_textos_caminhos_documentos_e_segredos_exportados': False}


def _read(root):
    payload = {'version': 1, 'jobs': [], 'executions': [], 'last_admission_order': 0}
    total = 0
    for name, group in (('fila', 'jobs'), ('execucoes', 'executions')):
        filename, table, expected = source.SPECS[name]
        path = Path(root) / filename
        if not source.regular_file(path):
            raise AccessReviewHistoryError('dados_invalidos')
        size = path.stat().st_size
        for suffix in ('-wal', '-shm'):
            sidecar = Path(str(path) + suffix)
            if source.regular_file(sidecar):
                size += sidecar.stat().st_size
        if size > source.MAX_BYTES:
            raise AccessReviewHistoryError('limite_leitura')
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&cache=private', uri=True, timeout=2)) as db:
            db.execute('PRAGMA query_only=ON')
            db.set_authorizer(source.authorizer(table, {key[0] for key in expected} | {'ROWID', 'rowid'}))
            deadline = monotonic() + 10
            db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
            db.execute('BEGIN')
            columns = db.execute('PRAGMA table_info(' + table + ')').fetchall()
            if tuple((row[1], row[2].upper(), row[3], row[5]) for row in columns) != expected:
                raise AccessReviewHistoryError('dados_invalidos')
            column = 'payload' if group == 'jobs' else 'payload_json'
            count, maximum, amount = db.execute('SELECT count(*),coalesce(max(length(CAST(' + column +
                ' AS BLOB))),0),coalesce(sum(length(CAST(' + column + ' AS BLOB))),0) FROM ' + table).fetchone()
            total += amount
            if count > MAX_ROWS or maximum > MAX_PAYLOAD_BYTES or total > MAX_TOTAL_BYTES:
                raise AccessReviewHistoryError('limite_leitura')
            if group == 'jobs':
                active = db.execute("SELECT count(*) FROM jobs WHERE state NOT IN ('completed','failed')").fetchone()[0]
                if active:
                    raise AccessReviewHistoryError('fonte_ativa')
                rows = db.execute('SELECT id,rowid,created,state,payload FROM jobs ORDER BY rowid')
                keys = ('id', 'admission_order', 'created', 'state', 'payload')
            else:
                rows = db.execute('SELECT execution_id,occurred_at,status,payload_json,created_at '
                                  'FROM audit_execution ORDER BY execution_id')
                keys = ('execution_id', 'occurred_at', 'status', 'payload_json', 'created_at')
            payload[group] = [dict(zip(keys, values)) for values in rows]
    payload['last_admission_order'] = max((row['admission_order'] for row in payload['jobs']), default=0)
    return validate(payload)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def read_history(root=source.DATA_ROOT):
    try:
        first = _read(root)
        before = fingerprint(first)
        if fingerprint(_read(root)) != before:
            raise AccessReviewHistoryError('conflito')
        return PreparedHistory(first, before)
    except AccessReviewHistoryError:
        raise
    except (OSError, ValueError, TypeError, sqlite3.Error, OverflowError, RecursionError):
        raise AccessReviewHistoryError('dados_invalidos') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=source.DATA_ROOT)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(read_history(args.root).summary(), indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except AccessReviewHistoryError as error:
        print(json.dumps({'modo': 'simulacao_historico_revisao_nao_confirmada', 'codigo': error.code,
                          'postgresql_acessado': False, 'backend_alterado': False, 'jobs_executados': False,
                          'ids_payloads_e_segredos_exportados': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
