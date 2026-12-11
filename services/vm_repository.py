"""VM SQL repository foundation. No runtime hooks, local data files or fallback."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import ipaddress
import json
import os
from uuid import uuid4


CATALOG_FIELDS = frozenset({'id', 'name', 'ip', 'regional', 'description', 'grupo', 'tipo'})
DECLARATION_FIELDS = frozenset({'status', 'last_check', 'ipAddresses', 'host_id', 'host_name',
                               'operatingSystem', 'processors', 'memory', 'uptime', 'details', 'coletado_em'})
ORIGINS = frozenset({'legado_json', 'operador', 'verificador_web_declarado', 'vm_manager_declarado'})
PRIVATE_FIELDS = frozenset({'password', 'senha', 'username', 'usuario', 'secret', 'token', 'access_token',
                            'refresh_token', 'client_secret', 'private_key', 'credential_ref', 'credentials',
                            'authorization'})
READ_SQL = (
    'SELECT c.id,host(c.ip),c.codigo_regional,c.cadastro,c.revisao,d.campos,d.origem,host(d.ip_declarado),'
    'EXISTS(SELECT 1 FROM operacional.vm_runtime_acesso a WHERE a.vm_id=c.id) '
    'FROM operacional.vm_runtime_cadastro c LEFT JOIN operacional.vm_runtime_declaracoes d ON d.vm_id=c.id'
)


class VMRepositoryError(RuntimeError):
    def __init__(self, code='indisponivel'):
        allowed = {'indisponivel', 'dados_invalidos', 'vinculo_invalido', 'conflito', 'nao_encontrada', 'credencial_indisponivel'}
        self.code = code if code in allowed else 'indisponivel'
        super().__init__('Operacao SQL de VM nao confirmada (' + self.code + '). Nenhum fallback local permitido.')


@dataclass(frozen=True, repr=False)
class VMCredentials:
    username: str
    password: str


@dataclass(frozen=True, repr=False)
class VMRecord:
    catalog: dict
    regional_code: str
    revision: int
    declarations: dict
    declaration_origin: str | None
    declaration_ip: str | None
    credential_available: bool

    def native(self):
        # Old-IP declarations remain inspectable but must not describe a new target.
        fields = self.declarations if self.declaration_ip == self.catalog['ip'] else {}
        return deepcopy({**self.catalog, **fields})


def _text(value, maximum=240):
    if not isinstance(value, str) or not value.strip() or '\x00' in value or len(value) > maximum:
        raise VMRepositoryError('dados_invalidos')
    return value


def _identifier(value):
    value = _text(value)
    if value != value.strip():
        raise VMRepositoryError('dados_invalidos')
    return value


def _address(value):
    try:
        parsed = ipaddress.ip_address(_text(value, 120))
        if getattr(parsed, 'scope_id', None):
            raise ValueError()
        return str(parsed)
    except ValueError:
        raise VMRepositoryError('dados_invalidos') from None


def _no_private_keys(value, depth=0):
    if depth > 32:
        raise VMRepositoryError('dados_invalidos')
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or key.casefold() in PRIVATE_FIELDS:
                raise VMRepositoryError('dados_invalidos')
            _no_private_keys(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _no_private_keys(item, depth + 1)
    elif value is not None and type(value) not in (str, int, float, bool):
        raise VMRepositoryError('dados_invalidos')


def _json(value):
    try:
        _no_private_keys(value)
        raw = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw) > 1_000_000:
            raise ValueError()
        return raw
    except (TypeError, ValueError, RecursionError):
        raise VMRepositoryError('dados_invalidos') from None


def validate_catalog(record, regional_code):
    if not isinstance(record, dict) or set(record) - CATALOG_FIELDS:
        raise VMRepositoryError('dados_invalidos')
    result = dict(record)
    _identifier(result.get('id'))
    _text(result.get('name'))
    result['ip'] = _address(result.get('ip'))
    label = _text(result.get('regional'))
    code = _identifier(regional_code)
    approved_rj = code == 'REG_RIO_DE_JANEIRO' and label.strip().casefold() == 'rio de janeiro'
    if label != code and not approved_rj:
        raise VMRepositoryError('vinculo_invalido')
    for key in ('description', 'grupo', 'tipo'):
        if key in result:
            value = result[key]
            if value is not None and (not isinstance(value, str) or '\x00' in value or len(value) > 2000):
                raise VMRepositoryError('dados_invalidos')
    _json(result)
    return result


def validate_declarations(fields, origin):
    if (not isinstance(fields, dict) or set(fields) - DECLARATION_FIELDS
            or not isinstance(origin, str) or origin not in ORIGINS):
        raise VMRepositoryError('dados_invalidos')
    _json(fields)
    result = deepcopy(fields)
    for key in ('last_check', 'coletado_em'):
        value = result.get(key)
        if value is not None:
            try:
                if not isinstance(value, str) or 'T' not in value:
                    raise ValueError()
                datetime.fromisoformat(value)
            except ValueError:
                raise VMRepositoryError('dados_invalidos') from None
    for key in ('processors', 'memory', 'uptime'):
        value = result.get(key)
        if value is not None and (type(value) not in (int, float) or value < 0):
            raise VMRepositoryError('dados_invalidos')
    for key in ('status', 'host_id', 'host_name', 'operatingSystem'):
        if key in result and result[key] is not None:
            _text(result[key], 2000)
    if 'details' in result and result['details'] is not None and not isinstance(result['details'], dict):
        raise VMRepositoryError('dados_invalidos')
    if 'ipAddresses' in result:
        if not isinstance(result['ipAddresses'], list):
            raise VMRepositoryError('dados_invalidos')
        for value in result['ipAddresses']:
            _address(value)
    _json(result)
    return result


def _decode(row):
    if row is None:
        raise VMRepositoryError('nao_encontrada')
    if len(row) != 9 or type(row[4]) is not int or row[4] < 1 or type(row[8]) is not bool:
        raise VMRepositoryError('dados_invalidos')
    catalog = validate_catalog(row[3], row[2])
    if catalog['id'] != row[0] or catalog['ip'] != row[1]:
        raise VMRepositoryError('dados_invalidos')
    if row[5] is None:
        if row[6] is not None or row[7] is not None:
            raise VMRepositoryError('dados_invalidos')
        fields = {}
    else:
        fields = validate_declarations(row[5], row[6])
        _address(row[7])
    return VMRecord(catalog, row[2], row[4], fields, row[6], row[7], row[8])


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise VMRepositoryError('indisponivel')
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class VMRepository:
    def __init__(self, *, connection_factory=None, protector=None, require_activation=False):
        self._connection_factory = connection_factory or _default_connection
        self._protector = protector
        self._require_activation = require_activation

    def _codec(self):
        if self._protector is None:
            from services.vm_key import runtime_protector
            self._protector = runtime_protector()
        return self._protector

    def _mechanism(self):
        return getattr(self._codec(), 'mechanism', 'windows-dpapi-current-user-v1')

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
                    _identity(cursor)
                    if self._require_activation:
                        cursor.execute('SELECT version FROM operacional.vm_runtime_ativacao WHERE id=1')
                        if cursor.fetchone() != (1,):
                            raise VMRepositoryError()
                    yield cursor
        except VMRepositoryError:
            raise
        except Exception as exc:
            code = 'conflito' if getattr(exc, 'sqlstate', None) == '23505' else 'indisponivel'
            raise VMRepositoryError(code) from None

    def _seal(self, vm_id, credentials):
        try:
            if not isinstance(credentials, VMCredentials):
                raise ValueError()
            _text(credentials.username, 2000)
            # Password whitespace is significant and must never be stripped.
            if not isinstance(credentials.password, str) or not credentials.password or '\x00' in credentials.password or len(credentials.password) > 65536:
                raise ValueError()
            raw = json.dumps({'version': 1, 'vm_id': vm_id, 'username': credentials.username,
                              'password': credentials.password}, ensure_ascii=True)
            protected = bytes(self._codec().protect(raw))
            if not protected or self._codec().unprotect(protected) != raw:
                raise ValueError()
            return protected
        except Exception:
            raise VMRepositoryError('credencial_indisponivel') from None

    @staticmethod
    def _read(cursor, vm_id, *, lock=False):
        if lock:
            # Read joined declarations in a NEW statement after acquiring the lock:
            # a concurrent writer may update only the child row while we wait.
            cursor.execute('SELECT id FROM operacional.vm_runtime_cadastro WHERE id=%s FOR UPDATE', (vm_id,))
            if cursor.fetchone() != (vm_id,):
                raise VMRepositoryError('nao_encontrada')
        cursor.execute(READ_SQL + ' WHERE c.id=%s', (vm_id,))
        return _decode(cursor.fetchone())

    @staticmethod
    def _revision(record, expected):
        if type(expected) is not int or expected < 1 or record.revision != expected:
            raise VMRepositoryError('conflito')

    @staticmethod
    def _regional(cursor, code):
        cursor.execute('SELECT codigo FROM operacional.regionais WHERE codigo=%s AND presente_no_cadastro', (code,))
        if cursor.fetchone() != (code,):
            raise VMRepositoryError('vinculo_invalido')

    def list(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL + ' ORDER BY c.id COLLATE "C"')
            return [_decode(row) for row in cursor.fetchall()]

    def get(self, vm_id):
        with self._cursor() as cursor:
            return self._read(cursor, _identifier(vm_id))

    def create(self, catalog, regional_code, *, credentials=None):
        if not isinstance(catalog, dict):
            raise VMRepositoryError('dados_invalidos')
        record = validate_catalog({'id': 'vm-' + str(uuid4()), **catalog}, regional_code)
        protected = self._seal(record['id'], credentials) if credentials is not None else None
        with self._cursor(write=True) as cursor:
            self._regional(cursor, regional_code)
            cursor.execute('INSERT INTO operacional.vm_runtime_cadastro (id,ip,codigo_regional,cadastro) VALUES (%s,%s::inet,%s,%s::jsonb)',
                           (record['id'], record['ip'], regional_code, _json(record)))
            if protected is not None:
                cursor.execute('INSERT INTO operacional.vm_runtime_acesso (vm_id,mecanismo,credencial) VALUES (%s,%s,%s)',
                               (record['id'], self._mechanism(), protected))
            result = self._read(cursor, record['id'])
        return result

    def update_catalog(self, vm_id, changes, *, expected_revision, regional_code=None):
        if not isinstance(changes, dict) or set(changes) - (CATALOG_FIELDS - {'id'}):
            raise VMRepositoryError('dados_invalidos')
        with self._cursor(write=True) as cursor:
            old = self._read(cursor, _identifier(vm_id), lock=True)
            self._revision(old, expected_revision)
            code = old.regional_code if regional_code is None else regional_code
            record = validate_catalog({**old.catalog, **changes}, code)
            self._regional(cursor, code)
            cursor.execute('UPDATE operacional.vm_runtime_cadastro SET ip=%s::inet,codigo_regional=%s,cadastro=%s::jsonb,'
                           'revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP WHERE id=%s',
                           (record['ip'], code, _json(record), vm_id))
            result = self._read(cursor, vm_id)
        return result

    def update_declarations(self, vm_id, changes, *, origin, expected_ip):
        patch = validate_declarations(changes, origin)
        expected_ip = _address(expected_ip)
        with self._cursor(write=True) as cursor:
            old = self._read(cursor, _identifier(vm_id), lock=True)
            if old.catalog['ip'] != expected_ip:
                raise VMRepositoryError('conflito')
            previous = old.declarations if old.declaration_ip == expected_ip else {}
            fields = validate_declarations({**previous, **patch}, origin)
            cursor.execute('INSERT INTO operacional.vm_runtime_declaracoes (vm_id,campos,origem,ip_declarado) VALUES (%s,%s::jsonb,%s,%s::inet) '
                           'ON CONFLICT(vm_id) DO UPDATE SET campos=EXCLUDED.campos,origem=EXCLUDED.origem,'
                           'ip_declarado=EXCLUDED.ip_declarado,atualizado_em=CURRENT_TIMESTAMP',
                           (vm_id, _json(fields), origin, expected_ip))
            result = self._read(cursor, vm_id)
        return result

    def set_credentials(self, vm_id, credentials, *, expected_revision):
        vm_id = _identifier(vm_id)
        protected = self._seal(vm_id, credentials)
        with self._cursor(write=True) as cursor:
            old = self._read(cursor, vm_id, lock=True)
            self._revision(old, expected_revision)
            cursor.execute('INSERT INTO operacional.vm_runtime_acesso (vm_id,mecanismo,credencial) VALUES (%s,%s,%s) '
                           'ON CONFLICT(vm_id) DO UPDATE SET mecanismo=EXCLUDED.mecanismo,credencial=EXCLUDED.credencial,'
                           'atualizado_em=CURRENT_TIMESTAMP', (vm_id, self._mechanism(), protected))
            cursor.execute('UPDATE operacional.vm_runtime_cadastro SET revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP WHERE id=%s', (vm_id,))
            result = self._read(cursor, vm_id)
        return result

    def credentials(self, vm_id):
        vm_id = _identifier(vm_id)
        with self._cursor() as cursor:
            cursor.execute('SELECT mecanismo,credencial FROM operacional.vm_runtime_acesso WHERE vm_id=%s', (vm_id,))
            row = cursor.fetchone()
        return self._unseal(vm_id, row)

    def target(self, vm_id, *, expected_ip=None):
        """Read the target and its access blob in one consistent SQL snapshot."""
        vm_id = _identifier(vm_id)
        with self._cursor() as cursor:
            record = self._read(cursor, vm_id)
            if expected_ip is not None and record.catalog['ip'] != _address(expected_ip):
                raise VMRepositoryError('conflito')
            cursor.execute('SELECT mecanismo,credencial FROM operacional.vm_runtime_acesso WHERE vm_id=%s', (vm_id,))
            row = cursor.fetchone()
        return record, self._unseal(vm_id, row)

    def _unseal(self, vm_id, row):
        try:
            if row is None or row[0] != self._mechanism():
                raise ValueError()
            value = json.loads(self._codec().unprotect(bytes(row[1])))
            if (not isinstance(value, dict) or set(value) != {'version', 'vm_id', 'username', 'password'}
                    or type(value['version']) is not int or value['version'] != 1 or value['vm_id'] != vm_id):
                raise ValueError()
            _text(value['username'], 2000)
            if not isinstance(value['password'], str) or not value['password']:
                raise ValueError()
            return VMCredentials(value['username'], value['password'])
        except Exception:
            raise VMRepositoryError('credencial_indisponivel') from None

    def delete(self, vm_id, *, expected_revision):
        with self._cursor(write=True) as cursor:
            old = self._read(cursor, _identifier(vm_id), lock=True)
            self._revision(old, expected_revision)
            cursor.execute('DELETE FROM operacional.vm_runtime_cadastro WHERE id=%s', (vm_id,))
