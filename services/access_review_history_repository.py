"""Inactive authority for Access Review jobs/history. No executor, vault or source file imports."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import math
import os
import re

LOCK = (1179995906, 52)
MAX_ROWS, MAX_TOTAL_BYTES, MAX_PAYLOAD_BYTES = 100000, 64 * 1024**2, 16 * 1024**2
MAX_INTEGER = 2**63 - 1
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')
TABLES = {'jobs': 'access_review_jobs', 'executions': 'access_review_executions'}
COLUMNS = {'jobs': ('id', 'admission_order', 'created', 'state', 'payload'),
           'executions': ('execution_id', 'occurred_at', 'status', 'payload_json', 'created_at')}
MARKER = 'SELECT version,revisao,last_admission_order FROM operacional.access_review_history_runtime WHERE id=1'
SECRET_KEYS = {'password', 'senha', 'secret', 'clientsecret', 'apikey', 'accesstoken', 'refreshtoken',
               'idtoken', 'authorization', 'signedurl', 'privatekey', 'token', 'credentials', 'credenciais'}
SIGNED_VALUE = re.compile(r'(?:[?&](?:sig|access_token|client_secret|password|senha)=[^\s&]+|'
                          r'\bBearer\s+[A-Za-z0-9._~+/=-]{8,}|(?:https?|postgresql)://[^/\s:@]+:[^/\s@]+@)', re.I)


class AccessReviewHistoryError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado', 'fonte_ativa',
                                    'limite_leitura', 'campos_de_acesso_pendentes'} else 'indisponivel'
        super().__init__('Historico da Revisao de Acessos nao confirmado (' + self.code + ').')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AccessReviewHistoryError('dados_invalidos')
        result[key] = value
    return result


def _reject_constant(value):
    raise AccessReviewHistoryError('dados_invalidos')


def _scan(value, depth=0):
    if depth > 64:
        raise AccessReviewHistoryError('limite_leitura')
    if isinstance(value, dict):
        for key, item in value.items():
            if '\x00' in key:
                raise AccessReviewHistoryError('dados_invalidos')
            normalized = re.sub(r'[_ -]', '', key).casefold()
            if normalized in SECRET_KEYS and item not in (None, '', False, [], {}):
                raise AccessReviewHistoryError('campos_de_acesso_pendentes')
            _scan(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _scan(item, depth + 1)
    elif isinstance(value, str):
        if '\x00' in value:
            raise AccessReviewHistoryError('dados_invalidos')
        if SIGNED_VALUE.search(value):
            raise AccessReviewHistoryError('campos_de_acesso_pendentes')
    elif isinstance(value, float) and not math.isfinite(value):
        raise AccessReviewHistoryError('dados_invalidos')


def parse_payload(raw):
    if not isinstance(raw, str) or '\x00' in raw:
        raise AccessReviewHistoryError('dados_invalidos')
    if len(raw.encode('utf-8')) > MAX_PAYLOAD_BYTES:
        raise AccessReviewHistoryError('limite_leitura')
    try:
        value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
        if not isinstance(value, dict):
            raise AccessReviewHistoryError('dados_invalidos')
        _scan(value)
        return value
    except AccessReviewHistoryError:
        raise
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise AccessReviewHistoryError('dados_invalidos') from None


def _epoch(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 253402300800


def _date(value):
    if not isinstance(value, str) or len(value) > 128 or len(value) <= 10:
        return False
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).utcoffset() is not None
    except ValueError:
        return False


def validate(value):
    if (not isinstance(value, dict) or set(value) != {'version', 'jobs', 'executions', 'last_admission_order'}
            or type(value['version']) is not int or value['version'] != 1
            or type(value['last_admission_order']) is not int
            or not 0 <= value['last_admission_order'] <= MAX_INTEGER):
        raise AccessReviewHistoryError('dados_invalidos')
    total_bytes, orders = 0, set()
    for group, columns in COLUMNS.items():
        rows = value[group]
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise AccessReviewHistoryError('limite_leitura')
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(columns):
                raise AccessReviewHistoryError('dados_invalidos')
            identity = row['id'] if group == 'jobs' else row['execution_id']
            if not isinstance(identity, str) or not IDENTIFIER.fullmatch(identity) or identity in seen:
                raise AccessReviewHistoryError('dados_invalidos')
            seen.add(identity)
            raw = row['payload'] if group == 'jobs' else row['payload_json']
            data = parse_payload(raw)
            total_bytes += len(raw.encode('utf-8'))
            if total_bytes > MAX_TOTAL_BYTES:
                raise AccessReviewHistoryError('limite_leitura')
            if group == 'jobs':
                order = row['admission_order']
                if (type(order) is not int or not 1 <= order <= value['last_admission_order'] or order in orders
                        or not _epoch(row['created']) or not _epoch(data.get('created_at'))
                        or row['state'] not in ('queued', 'running', 'completed', 'failed')
                        or data.get('id') != identity or data.get('status') != row['state']
                        or data.get('created_at') != row['created']):
                    raise AccessReviewHistoryError('dados_invalidos')
                orders.add(order)
                # A requester is attribution, not a technical credential. Actual
                # root/meta technical usernames require explicit DPAPI mapping.
                for node in (data, data.get('meta', {})):
                    if not isinstance(node, dict):
                        raise AccessReviewHistoryError('dados_invalidos')
                    if any(node.get(key) for key in ('username', 'senha', 'technical_user', 'service_account')):
                        raise AccessReviewHistoryError('campos_de_acesso_pendentes')
                attribution = data.get('meta', {}).get('attribution')
                if attribution is not None:
                    if not isinstance(attribution, dict) or set(attribution) != {'trigger', 'requester'}:
                        raise AccessReviewHistoryError('dados_invalidos')
                    trigger, requester = attribution['trigger'], attribution['requester']
                    if not ((trigger == 'monthly' and requester is None) or
                            (trigger == 'manual' and isinstance(requester, str) and requester.strip()
                             and len(requester) <= 160 and not re.search(r'[\x00-\x1f\x7f]', requester))):
                        raise AccessReviewHistoryError('dados_invalidos')
            elif (row['status'] not in ('SUCESSO', 'FALHA') or data.get('execucao_id') != identity
                    or data.get('status') != row['status'] or data.get('data') != row['occurred_at']
                    or not _date(row['occurred_at']) or not _date(row['created_at'])):
                raise AccessReviewHistoryError('dados_invalidos')
    result = deepcopy(value)
    result['jobs'].sort(key=lambda row: row['admission_order'])
    result['executions'].sort(key=lambda row: row['execution_id'])
    return result


def public_digest(value):
    value = validate(value)
    public = {'version': value['version'], 'last_admission_order': value['last_admission_order'],
        'jobs': [{key: row[key] for key in ('id', 'admission_order', 'created', 'state')} for row in value['jobs']],
        'executions': [{key: row[key] for key in ('execution_id', 'occurred_at', 'status', 'created_at')}
                       for row in value['executions']]}
    return hashlib.sha256(json.dumps(public, sort_keys=True, ensure_ascii=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True, repr=False)
class HistorySnapshot:
    revision: int
    payload: dict = field(repr=False)


def _connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise AccessReviewHistoryError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


def _read(cursor):
    cursor.execute(MARKER)
    marker = cursor.fetchone()
    if marker is None:
        raise AccessReviewHistoryError('nao_inicializado')
    if (len(marker) != 3 or type(marker[0]) is not int or marker[0] != 1
            or type(marker[1]) is not int or not 1 <= marker[1] <= MAX_INTEGER):
        raise AccessReviewHistoryError('dados_invalidos')
    result = {'version': 1, 'last_admission_order': marker[2]}
    for group, table in TABLES.items():
        cursor.execute('SELECT ' + ','.join(COLUMNS[group]) + ' FROM operacional.' + table +
                       ' ORDER BY ' + ('admission_order' if group == 'jobs' else 'execution_id') +
                       ' LIMIT ' + str(MAX_ROWS + 1))
        rows = cursor.fetchall()
        if any(len(row) != len(COLUMNS[group]) for row in rows):
            raise AccessReviewHistoryError('dados_invalidos')
        result[group] = [dict(zip(COLUMNS[group], row)) for row in rows]
    return HistorySnapshot(marker[1], validate(result))


class AccessReviewHistoryRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self.connection_factory = connection_factory or _connection
        self.identity_validator = identity_validator

    @contextmanager
    def _cursor(self, *, write=False):
        try:
            from services.operational_postgres import _identity
            with self.connection_factory(read_only=not write) as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL lock_timeout='2s'")
                    cursor.execute("SET LOCAL statement_timeout='10s'")
                    (self.identity_validator or _identity)(cursor)
                    if write:
                        cursor.execute('SELECT pg_advisory_xact_lock(%s,%s)', LOCK)
                    yield cursor
        except AccessReviewHistoryError:
            raise
        except Exception as error:
            code = getattr(error, 'sqlstate', None)
            safe = AccessReviewHistoryError('conflito' if code in ('23505', '23503') else 'indisponivel')
            safe.sqlstate = code if isinstance(code, str) and re.fullmatch('[0-9A-Z]{5}', code) else None
            raise safe from None

    def read(self):
        with self._cursor() as cursor:
            return _read(cursor)

    def initialize(self, payload, *, verify_sources):
        payload = validate(payload)
        if not callable(verify_sources):
            raise AccessReviewHistoryError('dados_invalidos')
        if any(row['state'] not in ('completed', 'failed') for row in payload['jobs']):
            raise AccessReviewHistoryError('fonte_ativa')
        with self._cursor(write=True) as cursor:
            for table in ('access_review_history_runtime', *TABLES.values()):
                cursor.execute('SELECT count(*) FROM operacional.' + table)
                if cursor.fetchone() != (0,):
                    raise AccessReviewHistoryError('conflito')
            if verify_sources() is not True:
                raise AccessReviewHistoryError('conflito')
            for group, table in TABLES.items():
                columns = COLUMNS[group]
                for row in payload[group]:
                    cursor.execute('INSERT INTO operacional.' + table + ' (' + ','.join(columns) + ') VALUES (' +
                                   ','.join('%s' for _ in columns) + ')', tuple(row[key] for key in columns))
            cursor.execute('INSERT INTO operacional.access_review_history_runtime '
                           '(id,version,revisao,last_admission_order,digest_inicial) VALUES (1,1,1,%s,%s)',
                           (payload['last_admission_order'], public_digest(payload)))
            result = _read(cursor)
            if result.payload != payload or verify_sources() is not True:
                raise AccessReviewHistoryError('conflito')
        return result
