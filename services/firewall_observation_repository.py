"""Inactive firewall observation authority; preserve license evidence, no collectors."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
import math
import os
from urllib.parse import urlsplit

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,relatorio FROM operacional.firewall_observation_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,relatorio,atualizado_em FROM operacional.firewall_observation_runtime WHERE id=1'


class FirewallObservationError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Observacao SQL de firewalls nao confirmada (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class ObservationSnapshot:
    revision: int
    payload: object
    stored_at: object = None


MAX_BYTES = 16_000_000
TOTALS = frozenset({'total_firewalls', 'total_firewalls_online', 'total_firewalls_offline',
    'total_firewalls_inativos', 'total_firewalls_maintenance', 'total_alertas', 'total_expirados'})
ROOT_FIELDS = TOTALS | {'success', 'atualizado_em', 'firewalls_por_regional', 'message', 'usando_cache'}
FIREWALL_FIELDS = frozenset({'codigo_regional', 'nome', 'hostname', 'ip', 'status', 'conn_status',
    'dev_status', 'model', 'modelo', 'serial', 'firmware', 'firmware_display', 'firmware_update',
    'licencas', 'licencas_criticas', 'licencas_expiradas', 'licencas_vencimento_critico',
    'ultima_verificacao', 'ultima_verificacao_formatada', 'status_disponibilidade', 'em_manutencao',
    'status_controladora', 'maintenance_source', 'maintenance_scope', 'zabbix_hostid', 'zabbix_host',
    'maintenanceid', 'erro', 'atualizado_em'})
LICENSE_FIELDS = frozenset({'nome', 'tipo', 'status', 'dias_restantes', 'expiracao',
    'tipo_licenca', 'notificacao_critica', 'notificacao_expirada', 'motivo', 'detalhe', 'origem',
    'descricao', 'ultima_coleta_valida', 'dados_anteriores', 'status_ultima_coleta_valida',
    'status_indisponivel', 'prazo_conhecido', 'alerta_vencimento', 'vencimento_critico', 'coletado_em'})
FIRMWARE_FIELDS = frozenset({'state', 'label', 'url', 'message', 'checked_at_display',
    'stale', 'update_kind', 'available_version'})
LICENSE_FLAGS = frozenset({'notificacao_critica', 'notificacao_expirada', 'dados_anteriores',
    'status_indisponivel', 'prazo_conhecido', 'alerta_vencimento', 'vencimento_critico'})


def _scalar(value):
    if isinstance(value, str):
        if len(value) > 16000 or '\x00' in value:
            raise FirewallObservationError('dados_invalidos')
        try:
            value.encode('utf-8')
        except UnicodeError:
            raise FirewallObservationError('dados_invalidos') from None
    elif value is not None and type(value) not in (int, float, bool):
        raise FirewallObservationError('dados_invalidos')
    if type(value) is float and not math.isfinite(value):
        raise FirewallObservationError('dados_invalidos')
    if type(value) is int and not -(2**63) <= value <= MAX_REVISION:
        raise FirewallObservationError('dados_invalidos')


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise FirewallObservationError('dados_invalidos')
    _scalar(value)


def _object(value, allowed):
    if not isinstance(value, dict) or set(value) - allowed:
        raise FirewallObservationError('dados_invalidos')


def _flag(value):
    if value is not None and type(value) is not bool:
        raise FirewallObservationError('dados_invalidos')


def validate_report(payload):
    _object(payload, ROOT_FIELDS)
    groups = payload.get('firewalls_por_regional')
    if not isinstance(groups, dict):
        raise FirewallObservationError('dados_invalidos')
    for key, value in payload.items():
        if key == 'firewalls_por_regional':
            continue
        _scalar(value)
        if key in TOTALS and (type(value) is not int or value < 0):
            raise FirewallObservationError('dados_invalidos')
        if key in {'success', 'usando_cache'}:
            _flag(value)
    serials = set()
    for code, records in groups.items():
        _identifier(code)
        if code != code.strip() or not isinstance(records, list):
            raise FirewallObservationError('dados_invalidos')
        for record in records:
            _object(record, FIREWALL_FIELDS)
            _identifier(record.get('serial'))
            _identifier(record.get('nome') or record.get('hostname'))
            identity = record['serial'].casefold()
            if identity in serials or identity in {'n/a', 'unknown', '-'}:
                raise FirewallObservationError('dados_invalidos')
            serials.add(identity)
            if 'codigo_regional' in record and record['codigo_regional'] != code:
                raise FirewallObservationError('dados_invalidos')
            for key, value in record.items():
                if key == 'licencas':
                    if value is None:
                        continue
                    if not isinstance(value, list):
                        raise FirewallObservationError('dados_invalidos')
                    for item in value:
                        _object(item, LICENSE_FIELDS)
                        _identifier(item.get('nome') or item.get('tipo'))
                        for name, scalar in item.items():
                            _scalar(scalar)
                            if name in LICENSE_FLAGS:
                                _flag(scalar)
                            if name == 'expiracao' and type(scalar) is bool:
                                raise FirewallObservationError('dados_invalidos')
                            if name == 'dias_restantes' and scalar is not None and type(scalar) is not int:
                                raise FirewallObservationError('dados_invalidos')
                elif key in {'firmware_update', 'ultima_verificacao_formatada'}:
                    if value is None:
                        continue
                    allowed = FIRMWARE_FIELDS if key == 'firmware_update' else {'completa', 'data', 'hora'}
                    _object(value, allowed)
                    for name, scalar in value.items():
                        _scalar(scalar)
                        if key == 'firmware_update' and name == 'stale':
                            _flag(scalar)
                        elif scalar is not None and not isinstance(scalar, str):
                            raise FirewallObservationError('dados_invalidos')
                        if key == 'firmware_update' and name == 'url' and scalar:
                            try:
                                url = urlsplit(scalar)
                            except ValueError:
                                raise FirewallObservationError('dados_invalidos') from None
                            if (url.scheme != 'https' or url.netloc != 'docs.fortinet.com'
                                    or url.query or url.fragment):
                                raise FirewallObservationError('dados_invalidos')
                else:
                    _scalar(value)
                    if key == 'em_manutencao':
                        _flag(value)
                    if key.startswith('licencas_') and (type(value) is not int or value < 0):
                        raise FirewallObservationError('dados_invalidos')
    try:
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw.encode()) > MAX_BYTES:
            raise FirewallObservationError('dados_invalidos')
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise FirewallObservationError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise FirewallObservationError('dados_invalidos')


def _decode(row):
    if row is None:
        raise FirewallObservationError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise FirewallObservationError()
    _revision(row[1])
    return ObservationSnapshot(row[1], validate_report(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise FirewallObservationError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class FirewallObservationRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None, projection_writer=None):
        self._connection_factory = connection_factory or _default_connection
        self._identity_validator = identity_validator
        self._projection_writer = projection_writer or _project_normalized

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
                        from services.firewall_observation_write_guard import lock_firewall_writes
                        lock_firewall_writes(cursor)
                    yield cursor
        except FirewallObservationError:
            raise
        except Exception as error:
            raise FirewallObservationError('conflito' if getattr(error, 'sqlstate', None) == '23505'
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
                raise FirewallObservationError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise FirewallObservationError()
            snapshot = _decode(row[:3])
            return ObservationSnapshot(snapshot.revision, snapshot.payload, row[3])

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise FirewallObservationError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.firewall_observation_runtime (id,version,relatorio) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise FirewallObservationError('conflito')
            self._projection_writer(cursor, payload)
            if verify_source is not None and verify_source() is False:
                raise FirewallObservationError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise FirewallObservationError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.firewall_observation_runtime '
                           'SET relatorio=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise FirewallObservationError('conflito')
            snapshot = _decode(row)
            if snapshot.revision != expected_revision + 1 or snapshot.payload != payload:
                raise FirewallObservationError('conflito')
            self._projection_writer(cursor, payload)
        return snapshot


def _project_normalized(cursor, payload):
    from services.operational_postgres import prepare_snapshot, _write_snapshot_cursor
    result = _write_snapshot_cursor(cursor, prepare_snapshot(payload))
    if result not in {'sincronizado', 'sem_alteracoes'}:
        raise FirewallObservationError('conflito')
