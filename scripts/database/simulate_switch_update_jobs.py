"""Simulate closed firmware history mapping. No SQL, vault writes, files or hardware modifications."""

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_switch_update_jobs_source as source
from services.switch_update_jobs_repository import SwitchJobsError, reference, validate_payload, public_digest


@dataclass(frozen=True, repr=False)
class PreparedHistory:
    payload: dict = field(repr=False)
    usernames: tuple = field(repr=False)
    source_fingerprint: str = field(repr=False)

    def summary(self):
        return {'modo': 'simulacao_historico_agendamentos_firmware_sem_postgresql',
                'agendamentos': len(self.payload['jobs']), 'tentativas': len(self.payload['attempts']),
                'rascunhos': len(self.payload['drafts']),
                'estados_agendamentos': dict(Counter(row['status'] for row in self.payload['jobs'])),
                'estados_tentativas': dict(Counter(row['status'] for row in self.payload['attempts'])),
                'usuarios_tecnicos_a_proteger_no_dpapi': len(self.usernames),
                'digest_carga': public_digest(self.payload),
                'digest_limitado_a_identidades_estados_datas_e_referencias': True,
                'ids_vinculos_textos_e_datas_preservados': True,
                'usuarios_tecnicos_substituidos_por_referencias_no_modelo_sql': True,
                'cofre_preparado_ou_validado': False,
                'postgresql_acessado': False, 'schema_sql_aplicado': False,
                'backend_alterado': False, 'arquivo_sqlite_origem_modificado': False,
                'scheduler_importado': False, 'jobs_executados': False,
                'equipamentos_consultados': False,
                'nomes_hosts_usuarios_caminhos_mensagens_e_segredos_exportados': False}


def authorize(action, first, second, database, trigger):
    if action == sqlite3.SQLITE_READ:
        if first in source.FIELDS and (not second or second in source.FIELDS[first]):
            return sqlite3.SQLITE_OK
        if first == 'sqlite_sequence' and second in ('name', 'seq'):
            return sqlite3.SQLITE_OK
    return source.authorize(action, first, second, database, trigger)


def read_history(path=source.DATABASE):
    path = Path(path)
    if not path.is_file():
        raise SwitchJobsError('dados_invalidos')
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&cache=private', uri=True, timeout=2)) as db:
            db.execute('PRAGMA query_only=ON')
            db.set_authorizer(authorize)
            db.execute('BEGIN')
            if not all(item['schema_compativel'] for item in source.schema_report(db).values()):
                raise SwitchJobsError('dados_invalidos')
            active = db.execute("SELECT count(*) FROM scheduled_updates WHERE status NOT IN ('completed','failed','cancelled','reviewed')").fetchone()[0]
            drafts = db.execute('SELECT count(*) FROM firmware_drafts').fetchone()[0]
            if active or drafts:
                raise SwitchJobsError('fonte_ativa')
            if db.execute('SELECT count(*) FROM scheduled_updates WHERE credential_blob IS NOT NULL').fetchone()[0]:
                raise SwitchJobsError('credenciais_pendentes')
            payload = {'version': 1, 'jobs': [], 'attempts': [], 'drafts': [], 'last_attempt_id': 0}
            private_rows, usernames = {}, []
            for group, table in (('jobs', 'scheduled_updates'), ('attempts', 'switch_update_attempts'), ('drafts', 'firmware_drafts')):
                columns = tuple(key for key in source.FIELDS[table] if key != 'credential_blob')
                rows = db.execute('SELECT ' + ','.join(columns) + ' FROM ' + table + ' ORDER BY id LIMIT ?',
                                  (source.MAX_DATES + 1,)).fetchall()
                if len(rows) > source.MAX_DATES:
                    raise SwitchJobsError('limite_leitura')
                private_rows[group] = rows
                for values in rows:
                    row = dict(zip(columns, values))
                    if group == 'jobs':
                        username = row.pop('username')
                        if not isinstance(username, str):
                            raise SwitchJobsError('dados_invalidos')
                        row['username_ref'] = reference(row['id'], 'username') if username else None
                        row['credential_ref'] = None
                        if username:
                            usernames.append((row['username_ref'], username))
                    payload[group].append(row)
            counter = db.execute("SELECT seq FROM sqlite_sequence WHERE name='switch_update_attempts'").fetchone()
            payload['last_attempt_id'] = counter[0] if counter else 0
            private_rows['counter'] = payload['last_attempt_id']
            payload = validate_payload(payload)
            private_hash = hashlib.sha256(json.dumps(private_rows, sort_keys=True, ensure_ascii=True,
                                          separators=(',', ':')).encode()).hexdigest()
            return PreparedHistory(payload, tuple(usernames), private_hash)
    except SwitchJobsError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        raise SwitchJobsError('dados_invalidos') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=source.DATABASE)
    args = parser.parse_args(argv)
    try:
        report = read_history(args.database).summary()
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return 0
    except SwitchJobsError as error:
        print(json.dumps({'modo': 'simulacao_historico_firmware_nao_confirmada', 'codigo': error.code,
                          'backend_alterado': False, 'jobs_executados': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
