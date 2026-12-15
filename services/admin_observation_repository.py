"""Inactive SQL authority for observed admins; no approvals, files or collection."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
import os

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,relatorio FROM operacional.admin_observation_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,relatorio,atualizado_em FROM operacional.admin_observation_runtime WHERE id=1'
LISTS = frozenset({'admins', 'novos', 'removidos', 'remocoes_pendentes'})
FLAGS = frozenset({'consulta_valida', 'consulta_indisponivel', 'monitoramento_limitado',
                   'offline', 'sem_permissao'})
TEXTS = frozenset({'nome', 'tipo', 'serial', 'firewall_serial', 'motivo',
                   'ultima_coleta_valida', 'filter_state'})
TOTALS = frozenset({'total_disp', 'total_alertas', 'total_offline', 'total_sem_perm',
                    'total_indisponivel', 'total_ok'})
EVENT_FIELDS = frozenset({'timestamp', 'device_id', 'device_name', 'usuario_op',
                         'acao', 'objeto', 'msg', 'nivel', 'interface'})


class AdminObservationError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Observacao SQL de admins nao confirmada (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class ObservationSnapshot:
    revision: int
    payload: dict
    stored_at: object = None


def _text(value, limit=4000, *, nullable=True, required=False):
    if value is None and nullable:
        return
    if (not isinstance(value, str) or len(value) > limit or '\x00' in value
            or (required and not value.strip())):
        raise AdminObservationError('dados_invalidos')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise AdminObservationError('dados_invalidos') from None


def validate_report(payload):
    if (not isinstance(payload, dict) or set(payload) - (TOTALS | {
            'atualizado_em', 'dispositivos', 'admin_eventos'})
            or not isinstance(payload.get('dispositivos'), dict)):
        raise AdminObservationError('dados_invalidos')
    _text(payload.get('atualizado_em'), 200)
    for name in TOTALS & payload.keys():
        if type(payload[name]) is not int or payload[name] < 0 or payload[name] > MAX_REVISION:
            raise AdminObservationError('dados_invalidos')
    for key, device in payload['dispositivos'].items():
        _text(key, 240, nullable=False, required=True)
        if (not isinstance(device, dict) or set(device) - (LISTS | FLAGS | TEXTS | {'filter_states'})
                or not isinstance(device.get('admins'), list)):
            raise AdminObservationError('dados_invalidos')
        for name in TEXTS & device.keys():
            _text(device[name], 16000 if name == 'motivo' else 4000)
        if device.get('tipo') not in ('fortigate', 'fortimanager', 'fortianalyzer'):
            raise AdminObservationError('dados_invalidos')
        for name in FLAGS & device.keys():
            if device[name] is not None and type(device[name]) is not bool:
                raise AdminObservationError('dados_invalidos')
        for name in (LISTS | {'filter_states'}) & device.keys():
            if not isinstance(device[name], list):
                raise AdminObservationError('dados_invalidos')
            for item in device[name]:
                _text(item, 240, nullable=False, required=True)
        if device.get('consulta_valida') is True and any(device.get(name) is True for name in FLAGS - {'consulta_valida'}):
            raise AdminObservationError('dados_invalidos')
    if 'admin_eventos' in payload:
        if not isinstance(payload['admin_eventos'], list):
            raise AdminObservationError('dados_invalidos')
        for event in payload['admin_eventos']:
            if not isinstance(event, dict) or set(event) - EVENT_FIELDS:
                raise AdminObservationError('dados_invalidos')
            for name, value in event.items():
                if name == 'timestamp' and type(value) is int and 0 <= value <= MAX_REVISION:
                    continue
                _text(value, 16000 if name == 'msg' else 4000)
    try:
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw.encode()) > 16_000_000:
            raise AdminObservationError('dados_invalidos')
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise AdminObservationError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise AdminObservationError('dados_invalidos')


def _decode(row):
    if row is None:
        raise AdminObservationError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise AdminObservationError()
    _revision(row[1])
    return ObservationSnapshot(row[1], validate_report(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise AdminObservationError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class AdminObservationRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self._connection_factory = connection_factory or _default_connection
        self._identity_validator = identity_validator

    @contextmanager
    def _cursor(self, *, write=False):
        try:
            from services.operational_postgres import _identity
            with self._connection_factory(read_only=not write) as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL lock_timeout='2s'")
                    cursor.execute("SET LOCAL statement_timeout='5s'")
                    (self._identity_validator or _identity)(cursor)
                    if write:
                        from services.admin_observation_write_guard import lock_observation_writes
                        lock_observation_writes(cursor)
                    yield cursor
        except AdminObservationError:
            raise
        except Exception as error:
            raise AdminObservationError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                        else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            snapshot = _decode(cursor.fetchone())
        return snapshot

    def read_published(self):
        with self._cursor() as cursor:
            cursor.execute(PUBLISHED_SQL)
            row = cursor.fetchone()
            if row is None:
                raise AdminObservationError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise AdminObservationError()
            snapshot = _decode(row[:3])
            result = ObservationSnapshot(snapshot.revision, snapshot.payload, row[3])
        return result

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise AdminObservationError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.admin_observation_runtime (id,version,relatorio) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise AdminObservationError('conflito')
            if verify_source is not None and verify_source() is False:
                raise AdminObservationError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise AdminObservationError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.admin_observation_runtime '
                           'SET relatorio=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise AdminObservationError('conflito')
            snapshot = _decode(row)
            if snapshot.revision != expected_revision + 1 or snapshot.payload != payload:
                raise AdminObservationError('conflito')
        return snapshot
