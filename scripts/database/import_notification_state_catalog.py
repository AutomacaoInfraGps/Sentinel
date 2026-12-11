"""Bootstrap a restricted notification-state mirror; simulation is the default."""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_notification_state_sources import LIST_FIELDS, TIME_FIELDS, _time_kind, _unique_keys
from scripts.database.import_firewall_cache import DatabaseProgress, ImportErrorSafe, _database_error
from scripts.database.import_server_catalog import _identity

SOURCE_ID = 'sentinel_estado_notificacoes_usuario'
TABLES = ('fontes_estado_notificacoes', 'usuarios_estado_notificacoes', 'marcas_estado_notificacoes')
BOOTSTRAP_LOCK = (0x4E4F5401, 33)
USER_COLUMNS = ('usuario_origem,vistos_presentes,dispensados_presentes,visualizacao_presente,'
                'visualizado_em_textual,limpeza_presente,limpo_em_textual')
MARK_COLUMNS = 'usuario_origem,tipo,ordem,notificacao_id'


@dataclass(frozen=True, repr=False)
class NotificationStateCatalog:
    source_sha256: str
    digest: str
    users: tuple
    marks: tuple

    def summary(self):
        return {'fonte': SOURCE_ID, 'sha256_arquivo_origem': self.source_sha256,
                'digest_carga': self.digest, 'usuarios': len(self.users),
                'marcas_vistas': sum(row[1] == 'vista' for row in self.marks),
                'marcas_dispensadas': sum(row[1] == 'dispensada' for row in self.marks),
                'datas_sem_fuso_preservadas_como_texto': sum(
                    _time_kind(row[index]) == 'sem_fuso' for row in self.users for index in (4, 6)),
                'usuarios_ids_mensagens_e_credenciais_exportados': False,
                'identidades_normalizadas_ou_fundidas': False,
                'datas_convertidas_ou_inferidas': False,
                'ausencia_de_campo_preservada': True, 'ordem_das_listas_preservada': True,
                'marcas_nao_comprovam_resolucao_do_alerta': True,
                'historico_de_acoes_nao_reconstruido': True,
                'sincronizacao_automatica_notificacoes': False,
                'leitura_e_escrita_do_sino_alteradas': False, 'arquivo_origem_modificado': False}


def _exact_text(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ImportErrorSafe('Identidade textual invalida; nenhum valor foi convertido.')
    return value


def build_notification_state_catalog(raw):
    try:
        payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
    except (ValueError, UnicodeError):
        raise ImportErrorSafe('JSON invalido ou com chaves repetidas.') from None
    if (not isinstance(payload, dict) or set(payload) != {'users'}
            or not isinstance(payload['users'], dict) or not payload['users']):
        raise ImportErrorSafe('Mapa de usuarios vazio, invalido ou fora do escopo revisado.')
    users, marks = [], []
    for username, state in sorted(payload['users'].items()):
        _exact_text(username)
        if username != username.strip():
            raise ImportErrorSafe('Identidade com espacos externos exige revisao; nenhuma normalizacao aplicada.')
        if not isinstance(state, dict) or set(state) - set(LIST_FIELDS + TIME_FIELDS):
            raise ImportErrorSafe('Estado de usuario fora do escopo revisado.')
        dates = []
        for field in TIME_FIELDS:
            value = state.get(field)
            if _time_kind(value) == 'invalido' or (value is not None and ('\x00' in value or value == '')):
                raise ImportErrorSafe('Data textual invalida; nenhum fuso ou horario foi inferido.')
            dates.append(value)
        users.append((username, 'seen_ids' in state, 'dismissed_ids' in state,
                      'viewed_at' in state, dates[0], 'cleared_at' in state, dates[1]))
        for field, kind in (('seen_ids', 'vista'), ('dismissed_ids', 'dispensada')):
            values = state.get(field, [])
            if not isinstance(values, list) or len(values) > 2000:
                raise ImportErrorSafe('Lista nula, invalida ou acima do limite revisado; nenhuma marca descartada.')
            valid = [_exact_text(value) for value in values]
            if len(set(valid)) != len(valid):
                raise ImportErrorSafe('Marca repetida na lista; nenhuma deduplicacao aplicada.')
            marks.extend((username, kind, order, value) for order, value in enumerate(valid, 1))
    source_hash = hashlib.sha256(raw).hexdigest()
    canonical = (1, SOURCE_ID, source_hash, users, marks)
    digest = hashlib.sha256(json.dumps(canonical, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
    return NotificationStateCatalog(source_hash, digest, tuple(users), tuple(marks))


def _inspect(cursor):
    counts = {}
    for table in TABLES:
        cursor.execute('SELECT count(*) FROM operacional.' + table)
        counts[table] = cursor.fetchone()[0]
    return {'contagens': counts, 'tabelas_estado_notificacoes_vazias': not any(counts.values())}


def inspect_notification_state_catalog(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        return _inspect(cursor)


def write_notification_state_catalog(connection, catalog, *, progress=None):
    progress = progress or DatabaseProgress()
    with connection.cursor() as cursor:
        progress.phase = 'validacao_destino'
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='5s'")
        cursor.execute("SET LOCAL statement_timeout='30s'")
        _identity(cursor)
        cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', BOOTSTRAP_LOCK)
        if cursor.fetchone() != (True,):
            raise ImportErrorSafe('Outra carga de estado de notificacoes em andamento.')
        # INSERT permits ROW EXCLUSIVE; stronger locks would require extra privileges.
        # The advisory lock serializes bootstrap attempts; the source PK rejects repeats.
        for table in TABLES:
            cursor.execute('LOCK TABLE operacional.' + table + ' IN ROW EXCLUSIVE MODE')
        if not _inspect(cursor)['tabelas_estado_notificacoes_vazias']:
            raise ImportErrorSafe('Estado de notificacoes ja carregado. Nao repetir a carga inicial.')
        progress.phase = 'insercao_estado_notificacoes'
        source = (SOURCE_ID, catalog.source_sha256, catalog.digest)
        cursor.execute('INSERT INTO operacional.fontes_estado_notificacoes '
                       '(id,arquivo_origem_sha256,digest_carga) VALUES (%s,%s,%s)', source)
        for row in catalog.users:
            cursor.execute('INSERT INTO operacional.usuarios_estado_notificacoes (fonte_id,' + USER_COLUMNS + ') '
                           'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', (SOURCE_ID, *row))
        for row in catalog.marks:
            cursor.execute('INSERT INTO operacional.marcas_estado_notificacoes (fonte_id,' + MARK_COLUMNS + ') '
                           'VALUES (%s,%s,%s,%s,%s)', (SOURCE_ID, *row))
        progress.phase = 'conferencia_final'
        cursor.execute('SELECT id,arquivo_origem_sha256,digest_carga FROM operacional.fontes_estado_notificacoes')
        if cursor.fetchall() != [source]:
            raise ImportErrorSafe('Conferencia de fonte divergente. Transacao cancelada.')
        cursor.execute('SELECT ' + USER_COLUMNS + ' FROM operacional.usuarios_estado_notificacoes WHERE fonte_id=%s', (SOURCE_ID,))
        users = tuple(sorted(cursor.fetchall()))
        cursor.execute('SELECT ' + MARK_COLUMNS + ' FROM operacional.marcas_estado_notificacoes WHERE fonte_id=%s', (SOURCE_ID,))
        if users != catalog.users or sorted(cursor.fetchall()) != sorted(catalog.marks):
            raise ImportErrorSafe('Conferencia integral de estado divergente. Transacao cancelada.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-database', action='store_true')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    progress = DatabaseProgress(phase='leitura_origem')
    try:
        sql = args.apply or args.check_database
        if sql and (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                    or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise ImportErrorSafe('Execute a operacao SQL somente no Rigel fora do perfil HML.')
        if sql and args.source is None:
            raise ImportErrorSafe('Operacao SQL exige --source com copia congelada revisada e restrita.')
        path = args.source or ROOT / 'output/notification_user_state.json'
        raw = path.read_bytes()
        catalog = build_notification_state_catalog(raw)
        if path.read_bytes() != raw:
            raise ImportErrorSafe('Fonte mudou durante a leitura. Operacao bloqueada.')
        if args.apply and args.expected_digest != catalog.digest:
            raise ImportErrorSafe('Gravacao exige digest exato da simulacao revisada.')
        result = {'modo': 'simulacao_sem_conexao_ao_banco', **catalog.summary()}
        if sql:
            from services.operational_postgres import connect_collector
            progress.phase = 'conexao'
            with connect_collector(read_only=not args.apply) as connection:
                if args.apply:
                    write_notification_state_catalog(connection, catalog, progress=progress)
                    result['modo'] = 'carga_inicial_estado_notificacoes_confirmada'
                else:
                    result['banco'] = inspect_notification_state_catalog(connection)
                    result['modo'] = 'conferencia_somente_leitura'
                progress.phase = 'finalizacao_transacao'
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except ImportErrorSafe as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(str(_database_error(progress.phase, exc)), file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
