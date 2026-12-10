"""Opt-in per-user notification state mirror; the JSON remains authoritative."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading

from core.secret_store import _InterprocessFileLock
from scripts.database.import_notification_state_catalog import (
    SOURCE_ID, TABLES, BOOTSTRAP_LOCK, USER_COLUMNS, MARK_COLUMNS, build_notification_state_catalog,
)
from services.operational_postgres import PROJECT_ROOT, SnapshotError, _identity, _safe_warning, connect_collector

CONFIG_PATH = PROJECT_ROOT / 'instance/operational-postgres-notification-state-shadow.json'
SOURCE_PATH = PROJECT_ROOT / 'output/notification_user_state.json'
PUBLICATION_PATH = PROJECT_ROOT / 'output/notification_state_postgres_publication.json'
LOCK_PATH = PROJECT_ROOT / 'instance/notification-state-shadow.lock'
POLL_SECONDS = 30
_worker = None
_worker_lock = threading.Lock()
SOURCE_SQL = ('SELECT arquivo_origem_sha256,digest_carga,arquivo_inicial_sha256,digest_inicial '
              'FROM operacional.fontes_estado_notificacoes WHERE id=%s')
MARKER_SQL = ('SELECT lido_em,conteudo_sha256,origem_config_sha256 '
              'FROM operacional.sincronizacoes_estado_notificacoes WHERE fonte_id=%s')


def _json(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise SnapshotError('Hash de estado de notificacoes invalido.')
    return value


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def _settings():
    try:
        settings = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError):
        return {}


def enabled():
    return allowed_runtime() and _settings().get('enabled') is True


@dataclass(frozen=True, repr=False)
class NotificationStateSnapshot:
    captured_at: datetime
    initial_digest: str
    config_hash: str
    digest: str
    catalog: object

    def receipt(self):
        return {'version': 1, 'capturado_em': self.captured_at.isoformat(),
                'digest_inicial': self.initial_digest, 'origem_config_sha256': self.config_hash,
                'conteudo_sha256': self.digest, 'sha256_arquivo': self.catalog.source_sha256}

    def summary(self):
        return {**self.catalog.summary(), **self.receipt(), 'sincronizacao_automatica_notificacoes': enabled(),
                'captura_nao_e_horario_das_acoes': True}


def prepare_snapshot(catalog, source_path, initial_digest, captured_at):
    _hash(initial_digest)
    if (not isinstance(captured_at, datetime) or captured_at.utcoffset() is None or captured_at > _now()):
        raise SnapshotError('Horario de captura invalido.')
    config_hash = hashlib.sha256(_json((SOURCE_ID, os.path.normcase(str(Path(source_path).resolve())), initial_digest))).hexdigest()
    digest = hashlib.sha256(_json((config_hash, catalog.digest))).hexdigest()
    return NotificationStateSnapshot(captured_at.astimezone(timezone.utc), initial_digest, config_hash, digest, catalog)


def read_current_snapshot(initial_digest=None, captured_at=None):
    if not allowed_runtime():
        raise SnapshotError('Execute somente no Rigel fora do perfil HML.')
    initial_digest = _hash(initial_digest if initial_digest is not None else _settings().get('initial_digest'))
    raw = SOURCE_PATH.read_bytes()
    catalog = build_notification_state_catalog(raw)
    if SOURCE_PATH.read_bytes() != raw:
        raise SnapshotError('Estado mudou durante a leitura. Banco preservado.')
    return prepare_snapshot(catalog, SOURCE_PATH, initial_digest, captured_at or _now())


def verify_current(snapshot):
    current = read_current_snapshot(snapshot.initial_digest, snapshot.captured_at)
    if current.receipt() != snapshot.receipt():
        raise SnapshotError('Fonte mudou desde a captura. Banco preservado.')


def save_publication(snapshot, path=PUBLICATION_PATH):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.notification-state-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(_json(snapshot.receipt()))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_publication(path=PUBLICATION_PATH):
    receipt = json.loads(Path(path).read_text(encoding='utf-8'))
    fields = {'version', 'capturado_em', 'digest_inicial', 'origem_config_sha256', 'conteudo_sha256', 'sha256_arquivo'}
    if not isinstance(receipt, dict) or set(receipt) != fields or type(receipt['version']) is not int or receipt['version'] != 1:
        raise SnapshotError('Recibo invalido.')
    for field in fields - {'version', 'capturado_em'}:
        _hash(receipt[field])
    captured = datetime.fromisoformat(receipt['capturado_em'])
    snapshot = read_current_snapshot(receipt['digest_inicial'], captured)
    if snapshot.receipt() != receipt:
        raise SnapshotError('Fonte ou recibo mudou. Capture e confira novamente.')
    return snapshot


def _read_content(cursor):
    cursor.execute('SELECT ' + USER_COLUMNS + ' FROM operacional.usuarios_estado_notificacoes '
                   'WHERE fonte_id=%s AND presente_na_fonte', (SOURCE_ID,))
    users = tuple(sorted(cursor.fetchall()))
    cursor.execute('SELECT ' + MARK_COLUMNS + ' FROM operacional.marcas_estado_notificacoes '
                   'WHERE fonte_id=%s AND presente_na_fonte', (SOURCE_ID,))
    marks = tuple(sorted(cursor.fetchall(), key=lambda row: (row[0], 0 if row[1] == 'vista' else 1, row[2])))
    return users, marks


def _validate_database(source, marker, content, snapshot):
    if source is None or len(source) != 4:
        raise SnapshotError('Carga inicial ausente.')
    for value in source:
        _hash(value)
    if source[3] != snapshot.initial_digest:
        raise SnapshotError('Carga inicial nao corresponde ao digest aprovado.')
    digest = hashlib.sha256(_json((1, SOURCE_ID, source[0], *content))).hexdigest()
    if digest != source[1]:
        raise SnapshotError('Conteudo SQL diverge da fonte registrada. Revisao exigida.')
    if marker is None:
        if source[:2] != source[2:]:
            raise SnapshotError('Fonte alterada sem marcador. Revisao exigida.')
    else:
        if (len(marker) != 3 or not isinstance(marker[0], datetime) or marker[0].utcoffset() is None
                or marker[0] > _now() or marker[2] != snapshot.config_hash
                or marker[1] != hashlib.sha256(_json((snapshot.config_hash, source[1]))).hexdigest()):
            raise SnapshotError('Marcador SQL ou origem divergentes.')


def inspect_snapshot(connection, snapshot):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute(SOURCE_SQL, (SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute(MARKER_SQL, (SOURCE_ID,))
        marker = cursor.fetchone()
        content = _read_content(cursor)
        _validate_database(source, marker, content, snapshot)
        verify_current(snapshot)
        return {**snapshot.summary(), 'modo': 'conferencia_sem_gravacao',
                'carga_inicial_compativel': True,
                'conteudo_atual_confere': content == (snapshot.catalog.users, snapshot.catalog.marks),
                'conteudo_ja_sincronizado': marker is not None and marker[1] == snapshot.digest,
                'ultima_leitura_sincronizada': marker[0].isoformat() if marker else None,
                'captura_mais_antiga': bool(marker and marker[0] > snapshot.captured_at),
                'usuarios_presentes_no_banco': len(content[0]), 'marcas_presentes_no_banco': len(content[1])}


def _write_rows(cursor, catalog):
    cursor.execute('UPDATE operacional.marcas_estado_notificacoes SET presente_na_fonte=false WHERE fonte_id=%s', (SOURCE_ID,))
    cursor.execute('UPDATE operacional.usuarios_estado_notificacoes SET presente_na_fonte=false WHERE fonte_id=%s', (SOURCE_ID,))
    updates = ','.join(column + '=EXCLUDED.' + column for column in USER_COLUMNS.split(',')[1:])
    for row in catalog.users:
        cursor.execute('INSERT INTO operacional.usuarios_estado_notificacoes (fonte_id,' + USER_COLUMNS + ') '
                       'VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(fonte_id,usuario_origem) DO UPDATE SET '
                       + updates + ',presente_na_fonte=true', (SOURCE_ID, *row))
    for row in catalog.marks:
        cursor.execute('INSERT INTO operacional.marcas_estado_notificacoes (fonte_id,' + MARK_COLUMNS + ') '
                       'VALUES (%s,%s,%s,%s,%s) ON CONFLICT(fonte_id,usuario_origem,tipo,notificacao_id) '
                       'DO UPDATE SET ordem=EXCLUDED.ordem,presente_na_fonte=true', (SOURCE_ID, *row))


def write_snapshot(connection, snapshot, *, validate_source=verify_current):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='2s'")
        cursor.execute("SET LOCAL statement_timeout='10s'")
        _identity(cursor)
        cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', BOOTSTRAP_LOCK)
        if cursor.fetchone() != (True,):
            raise SnapshotError('Outra carga de notificacoes em andamento.')
        for table in (*TABLES, 'sincronizacoes_estado_notificacoes'):
            cursor.execute('LOCK TABLE operacional.' + table + ' IN ROW EXCLUSIVE MODE')
        # Only the mutable source columns need UPDATE privilege for this row lock.
        cursor.execute(SOURCE_SQL + ' FOR UPDATE', (SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute(MARKER_SQL, (SOURCE_ID,))
        marker = cursor.fetchone()
        content = _read_content(cursor)
        _validate_database(source, marker, content, snapshot)
        if marker and marker[0] > snapshot.captured_at:
            return 'captura_mais_antiga_ignorada'
        if marker and marker[0] == snapshot.captured_at and marker[1] != snapshot.digest:
            raise SnapshotError('Conteudos conflitantes na mesma captura.')
        validate_source(snapshot)
        changed = source[:2] != (snapshot.catalog.source_sha256, snapshot.catalog.digest)
        if changed:
            _write_rows(cursor, snapshot.catalog)
        if _read_content(cursor) != (snapshot.catalog.users, snapshot.catalog.marks):
            raise SnapshotError('Conferencia integral divergente. Transacao cancelada.')
        validate_source(snapshot)
        cursor.execute('UPDATE operacional.fontes_estado_notificacoes SET arquivo_origem_sha256=%s,digest_carga=%s WHERE id=%s',
                       (snapshot.catalog.source_sha256, snapshot.catalog.digest, SOURCE_ID))
        cursor.execute('INSERT INTO operacional.sincronizacoes_estado_notificacoes '
                       '(fonte_id,lido_em,conteudo_sha256,origem_config_sha256) VALUES (%s,%s,%s,%s) '
                       'ON CONFLICT(fonte_id) DO UPDATE SET lido_em=EXCLUDED.lido_em,conteudo_sha256=EXCLUDED.conteudo_sha256,'
                       'origem_config_sha256=EXCLUDED.origem_config_sha256,sincronizado_em=CURRENT_TIMESTAMP',
                       (SOURCE_ID, snapshot.captured_at, snapshot.digest, snapshot.config_hash))
    return 'sincronizado' if changed else 'sem_alteracoes'


def poll_notification_state(logger):
    if not enabled():
        return False
    try:
        from services.notification_state_primary import enabled as primary_enabled
        if primary_enabled():
            return False
        with _InterprocessFileLock(LOCK_PATH, timeout=0.25):
            snapshot = read_current_snapshot()
            save_publication(snapshot, PUBLICATION_PATH)
            if not enabled() or _settings().get('initial_digest') != snapshot.initial_digest:
                return False
            with connect_collector() as connection:
                write_snapshot(connection, snapshot)
        return True
    except Exception as exc:
        _safe_warning(logger, 'falha_sincronizacao_estado_notificacoes', exc)
        return False


def start_notification_state_sync_worker(logger=None):
    global _worker
    if not allowed_runtime():
        return None
    logger = logger or logging.getLogger(__name__)
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                poll_notification_state(logger)
                threading.Event().wait(POLL_SECONDS)

        _worker = threading.Thread(target=run, name='sentinel-notification-state-shadow', daemon=True)
        _worker.start()
        return _worker
