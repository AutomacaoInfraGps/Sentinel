"""Inactive versioned configuration authority. No runtime selection or secret resolution."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
from uuid import UUID
from urllib.parse import urlsplit

SOURCES = ('auditorias', 'linux', 'admanager', 'firewalls', 'notifications', 'sharepoint')
AREAS = frozenset({'windows', 'linux', 'admanager', 'firewalls'})
NUMBERS = {'tentativas': (1,10), 'intervalo_segundos': (0,300), 'timeout_seconds': (60,43200),
           'retention_days': (1,3650), 'max_events': (10,10000),
           'automate_execution_timeout_seconds': (60,43200), 'automate_stop_grace_seconds': (5,300)}
URLS = {'linux': ('zabbix_url','grafana_url'), 'admanager': ('admanager_url',),
        'firewalls': ('fortianalyzer_url','fortimanager_url')}
WEB_FIELDS = {'browser_channel','verify_tls','allow_http','timeout_seconds','viewport'}
FIELDS = {'auditorias': set(NUMBERS) | {'areas','remover_prints_apos_validacao'},
          **{name: WEB_FIELDS | set(fields) for name,fields in URLS.items()},
          'notifications': {'sino_habilitado'}, 'sharepoint': {'enabled','site_url','folder_path'}}
FIELDS['firewalls'] |= {'fortianalyzer_adom','fortimanager_adom'}
MAX_REVISION = 2**63-1
MAX_BYTES = 6 * 1024**2
READ_SQL = 'SELECT version,revisao,estado FROM operacional.access_review_configuration_runtime WHERE id=1'
EXECUTION_READ_SQL = ('SELECT version,origem_revisao,estado,origem_tipo FROM '
                      'operacional.access_review_execution_configuration WHERE execution_id=%s')
EXECUTION_LOCK_SQL = ("SELECT pg_advisory_xact_lock_shared("
                      "hashtextextended('sentinel/access-review/config/' || %s,0))")


class ConfigurationStoreError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos','conflito','nao_inicializado','configuracao_historica_ausente'} else 'indisponivel'
        super().__init__('Configuracao original desta execucao nao localizada. Historico preservado.'
                         if self.code=='configuracao_historica_ausente' else
                         'Configuracao SQL da Revisao de Acessos nao confirmada ('+self.code+').')


def _require(condition):
    if not condition:
        raise ConfigurationStoreError('dados_invalidos')


def _text(value):
    _require(isinstance(value, str) and '\x00' not in value)
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ConfigurationStoreError('dados_invalidos') from None


def _url(value, *, allow_http=False):
    _text(value)
    if value == '':
        return
    try:
        parsed = urlsplit(value)
        _ = parsed.port
        _require(bool(parsed.hostname) and not parsed.username and not parsed.password
                 and not parsed.query and not parsed.fragment
                 and (parsed.scheme == 'https' or allow_http and parsed.scheme == 'http')
                 and not any(char.isspace() or ord(char)<32 for char in value))
    except ValueError:
        raise ConfigurationStoreError('dados_invalidos') from None


def validate(payload):
    _require(isinstance(payload, dict) and set(payload) == set(SOURCES))
    _require(isinstance(payload['auditorias'], dict))
    for name in SOURCES:
        config = payload[name]
        # None means file absent. Empty objects/absent fields remain distinct.
        if config is None:
            continue
        _require(isinstance(config, dict) and not set(config)-FIELDS[name])
        for key in ('verify_tls','allow_http','enabled','sino_habilitado','remover_prints_apos_validacao'):
            if key in config:
                _require(type(config[key]) is bool)
        if name == 'auditorias':
            for key,(low,high) in NUMBERS.items():
                if key in config:
                    _require(type(config[key]) is int and low <= config[key] <= high)
            if 'areas' in config:
                _require(isinstance(config['areas'], list) and bool(config['areas']))
                _require(all(isinstance(area,str) and area in AREAS for area in config['areas']))
        elif name in URLS:
            for key in URLS[name]:
                if key in config:
                    _url(config[key], allow_http=config.get('allow_http') is True)
            for key in ('browser_channel','fortimanager_adom','fortianalyzer_adom'):
                if key in config:
                    _text(config[key])
            if 'timeout_seconds' in config:
                _require(type(config['timeout_seconds']) is int and 1 <= config['timeout_seconds'] <= 43200)
            if 'viewport' in config:
                view = config['viewport']
                _require(isinstance(view,dict) and set(view) == {'width','height'})
                _require(all(type(value) is int and 1 <= value <= 65535 for value in view.values()))
        elif name == 'sharepoint':
            _require('enabled' in config)
            if 'site_url' in config:
                _url(config['site_url'])
            if 'folder_path' in config:
                _text(config['folder_path'])
            if config['enabled']:
                _require(bool(config.get('site_url')) and bool(config.get('folder_path')))
                site = urlsplit(config['site_url'])
                _require(site.hostname.endswith('.sharepoint.com') and site.port in (None,443))
                parts = config['folder_path'].split('/')
                _require(all(part and part not in ('.','..') and
                             not any(char in part for char in '\\:*?"<>|%#') and
                             not any(ord(char)<32 for char in part) for part in parts))
    try:
        _require(len(json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()) <= MAX_BYTES)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ConfigurationStoreError('dados_invalidos') from None
    return deepcopy(payload)


def public_digest(payload):
    state = validate(payload)
    projection = {}
    for name,config in state.items():
        projection[name] = None if config is None else {'campos': sorted(config),
            'valores': {key:value for key,value in config.items() if
                       type(value) in (bool,int) or name == 'auditorias' and key == 'areas'
                       or key == 'viewport'}}
    return hashlib.sha256(json.dumps(projection, sort_keys=True, separators=(',',':')).encode()).hexdigest()


@dataclass(frozen=True, repr=False)
class ConfigurationSnapshot:
    revision: int | None
    payload: dict
    origin: str = 'sql'


def _revision(value):
    _require(type(value) is int and 1 <= value <= MAX_REVISION)


def _decode(row):
    if row is None:
        raise ConfigurationStoreError('nao_inicializado')
    _require(len(row) == 3 and type(row[0]) is int and row[0] == 1)
    _revision(row[1])
    return ConfigurationSnapshot(row[1], validate(row[2]))


def _decode_execution(row):
    if row is None:
        raise ConfigurationStoreError('nao_inicializado')
    _require(len(row)==4 and type(row[0]) is int and row[0]==1)
    if row[3]=='legacy_missing':
        _require(row[1] is None and row[2] is None)
        raise ConfigurationStoreError('configuracao_historica_ausente')
    if row[3]=='sql':
        _revision(row[1])
    else:
        _require(row[3]=='legacy_copy' and row[1] is None)
    return ConfigurationSnapshot(row[1],validate(row[2]),row[3])


def _connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME','').upper() != 'RIGEL' or
            os.environ.get('SENTINEL_RUNTIME_MODE','production').strip().lower() != 'production'):
        raise ConfigurationStoreError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class AccessReviewConfigurationRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self.factory = connection_factory or _connection
        self.identity = identity_validator

    @contextmanager
    def cursor(self, *, write=False):
        try:
            from services.operational_postgres import _identity
            with self.factory(read_only=not write) as db:
                with db.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL lock_timeout='2s'")
                    cursor.execute("SET LOCAL statement_timeout='5s'")
                    (self.identity or _identity)(cursor)
                    yield cursor
        except ConfigurationStoreError:
            raise
        except Exception as error:
            raise ConfigurationStoreError('conflito' if getattr(error,'sqlstate',None) == '23505'
                                          else 'indisponivel') from None

    def read(self):
        with self.cursor() as cursor:
            cursor.execute(READ_SQL)
            return _decode(cursor.fetchone())

    def initialize(self, payload, *, verify_source=None):
        _require(verify_source is None or callable(verify_source))
        payload = validate(payload)
        with self.cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.access_review_configuration_runtime (id,version,estado) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,estado',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise ConfigurationStoreError('conflito')
            if verify_source is not None and verify_source() is False:
                raise ConfigurationStoreError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        _require(expected_revision < MAX_REVISION)
        payload = validate(payload)
        with self.cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.access_review_configuration_runtime '
                           'SET estado=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s RETURNING version,revisao,estado',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise ConfigurationStoreError('conflito')
            snapshot = _decode(row)
            if snapshot.revision != expected_revision+1 or snapshot.payload != payload:
                raise ConfigurationStoreError('conflito')
        return snapshot

    def execution(self, identifier, *, pin=False, source_identifier=None):
        _require(type(pin) is bool and (pin or source_identifier is None))
        try:
            identifier = UUID(str(identifier)).hex
            source_identifier = UUID(str(source_identifier)).hex if source_identifier is not None else None
        except (ValueError, TypeError, AttributeError):
            raise ConfigurationStoreError('dados_invalidos') from None
        with self.cursor(write=pin) as cursor:
            if pin:
                # Shared pin locks coexist with other first-pin contenders,
                # but block cleanup's exclusive UUID lock until copying commits.
                # Advisory locks need no UPDATE grant on immutable snapshots.
                for scope in sorted({identifier,source_identifier}-{None}):
                    cursor.execute(EXECUTION_LOCK_SQL,(scope,))
            cursor.execute(EXECUTION_READ_SQL, (identifier,))
            row = cursor.fetchone()
            if row is not None:
                return _decode_execution(row)
            if not pin:
                raise ConfigurationStoreError('nao_inicializado')
            if source_identifier is None:
                cursor.execute(READ_SQL)
                source = _decode(cursor.fetchone())
            else:
                cursor.execute(EXECUTION_READ_SQL, (source_identifier,))
                source = _decode_execution(cursor.fetchone())
            cursor.execute('INSERT INTO operacional.access_review_execution_configuration '
                           '(execution_id,version,origem_revisao,estado,origem_tipo) VALUES (%s,1,%s,%s::jsonb,%s) '
                           'ON CONFLICT (execution_id) DO NOTHING RETURNING version,origem_revisao,estado,origem_tipo',
                           (identifier, source.revision, json.dumps(source.payload, ensure_ascii=True, allow_nan=False),source.origin))
            inserted = cursor.fetchone()
            if inserted is not None:
                result = _decode_execution(inserted)
                if result != source:
                    raise ConfigurationStoreError('conflito')
                return result
            # A competing first pin wins. Never overwrite an execution's state.
            cursor.execute(EXECUTION_READ_SQL, (identifier,))
            return _decode_execution(cursor.fetchone())
