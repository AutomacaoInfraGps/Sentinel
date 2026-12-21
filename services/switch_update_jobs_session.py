"""PostgreSQL session for the scheduler's existing SQL contract.

Only application-owned query text belongs here. Values always remain bound
parameters. No SQLite database is opened and no backend flag is changed.
"""

from collections.abc import Mapping
import logging
import re

from services.switch_update_jobs_repository import (
    LOCK, READ_MARKER, SwitchJobsError, _default_connection, reference,
)

LOGGER = logging.getLogger(__name__)

TABLE_NAMES = {
    'scheduled_updates': 'operacional.switch_update_jobs',
    'switch_update_attempts': 'operacional.switch_update_job_attempts',
    'firmware_drafts': 'operacional.switch_update_firmware_drafts',
}
FIELD_NAMES = {'username': 'username_ref', 'credential_blob': 'credential_ref'}
TOKEN = re.compile(r"'(?:[^']|'')*'|[A-Za-z_][A-Za-z_0-9]*|\?|[^A-Za-z_'?]+")


def translate(query, parameters):
    if (not isinstance(query, str)
            or not re.match(r'^\s*(SELECT|INSERT|UPDATE|DELETE)\b', query, re.I)):
        raise SwitchJobsError('dados_invalidos')
    result, placeholders, tables, position = [], 0, set(), 0
    for match in TOKEN.finditer(query):
        if match.start() != position:
            raise SwitchJobsError('dados_invalidos')
        position = match.end()
        token = match.group()
        lowered = token.lower()
        # Delimiters/comment markers inside a quoted message are data. Outside
        # literals they are still forbidden, as are unterminated string literals.
        if not token.startswith("'") and any(x in token for x in (';', '--', '/*', '"')):
            raise SwitchJobsError('dados_invalidos')
        if token == '?':
            result.append('%s')
            placeholders += 1
        elif token.startswith("'"):
            result.append(token.replace('%', '%%'))
        elif lowered in TABLE_NAMES:
            result.append(TABLE_NAMES[lowered])
            tables.add(lowered)
        else:
            result.append(FIELD_NAMES.get(lowered, token).replace('%', '%%'))
    if position != len(query) or placeholders != len(parameters) or len(tables) != 1:
        raise SwitchJobsError('dados_invalidos')
    return ''.join(result)


class JobsRow(Mapping):
    def __init__(self, names, values, vault, usernames=None):
        self._names = tuple({'username_ref': 'username', 'credential_ref': 'credential_blob'}.get(n, n)
                            for n in names)
        self._values = dict(zip(self._names, values))
        self._vault = vault
        self._usernames = usernames

    def __iter__(self):
        return iter(self._names)

    def __len__(self):
        return len(self._names)

    def __getitem__(self, key):
        if isinstance(key, int):
            key = self._names[key]
        value = self._values[key]
        if key == 'username':
            if value is not None and self._usernames is not None:
                return self._usernames[value]
            return self._vault.username(value) if value is not None else ''
        if key == 'credential_blob':
            return self._vault.password_blob(value) if value is not None else None
        return value

    def __repr__(self):
        return '<JobsRow>'


class Result:
    def __init__(self, rows=(), rowcount=0):
        self._rows = iter(rows)
        self.rowcount = rowcount

    def fetchone(self):
        return next(self._rows, None)

    def fetchall(self):
        return list(self._rows)


class SwitchJobsSession:
    """Mirror SQLite autocommit plus BEGIN IMMEDIATE using a PG advisory lock.

    Closing an explicit uncommitted transaction always rolls it back. Newly
    prepared vault entries are retained on rollback or uncertain commit, so a
    connection failure never deletes credentials possibly referenced by SQL.
    Password cleanup runs only after confirmed commit and a new fenced SQL proof.
    """
    def __init__(self, vault, *, connection_factory=None, identity_validator=None):
        self.vault = vault
        self.explicit = False
        self.closed = False
        self._context = None
        self._connection = None
        self._cleanup_needed = False
        self.identity_validator = identity_validator
        try:
            self._context = (connection_factory or _default_connection)(read_only=False)
            self._connection = self._context.__enter__()
            if self._connection.autocommit:
                raise SwitchJobsError('dados_invalidos')
        except Exception:
            self.close()
            raise SwitchJobsError() from None

    def _begin(self, cursor, *, write):
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                       'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL lock_timeout='2s'")
        cursor.execute("SET LOCAL statement_timeout='10s'")
        if self.identity_validator is None:
            from services.operational_postgres import _identity
            _identity(cursor)
        else:
            self.identity_validator(cursor)
        if write:
            cursor.execute('SELECT pg_advisory_xact_lock(%s,%s)', LOCK)
        cursor.execute(READ_MARKER)
        marker = cursor.fetchone()
        if marker is None:
            raise SwitchJobsError('nao_inicializado')
        if len(marker) != 3 or marker[0] != 1 or type(marker[1]) is not int or marker[1] < 1:
            raise SwitchJobsError('dados_invalidos')

    def _prepare_insert(self, query, parameters):
        if not re.match(r'^\s*INSERT\s+INTO\s+scheduled_updates\b', query, re.I):
            return parameters
        match = re.fullmatch(r'\s*INSERT\s+INTO\s+scheduled_updates\s*\(([^)]+)\)\s*VALUES\s*\((.*)\)\s*',
                             query, re.I | re.S)
        if match is None:
            raise SwitchJobsError('dados_invalidos')
        columns = [c.strip().lower() for c in match[1].split(',')]
        expressions = re.findall(r"'(?:[^']|'')*'|\?|[0-9]+", match[2])
        if len(columns) != len(expressions) or len(columns) != len(set(columns)):
            raise SwitchJobsError('dados_invalidos')
        indexes = {}
        position = 0
        for column, expression in zip(columns, expressions):
            if expression == '?':
                indexes[column] = position
                position += 1
        if not all(key in indexes for key in ('id', 'username', 'credential_blob')):
            raise SwitchJobsError('dados_invalidos')
        values = list(parameters)
        user_ref, password_ref = self.vault.prepare_job(
            values[indexes['id']], values[indexes['username']], values[indexes['credential_blob']])
        values[indexes['username']], values[indexes['credential_blob']] = user_ref, password_ref
        return tuple(values)

    def execute(self, query, parameters=()):
        if self.closed:
            raise SwitchJobsError()
        try:
            if query.strip().upper() in ('BEGIN IMMEDIATE', 'BEGIN'):
                if self.explicit:
                    raise SwitchJobsError('conflito')
                with self._connection.cursor() as cursor:
                    self._begin(cursor, write=query.strip().upper() == 'BEGIN IMMEDIATE')
                self.explicit = True
                return Result()
            sql = translate(query, parameters)
            write = not query.lstrip().upper().startswith('SELECT')
            with self._connection.cursor() as cursor:
                if not self.explicit:
                    self._begin(cursor, write=write)
                parameters = self._prepare_insert(query, parameters)
                cursor.execute(sql, parameters)
                count = cursor.rowcount
                names = tuple(item.name for item in cursor.description) if cursor.description else ()
                values = cursor.fetchall() if names else []
                usernames = None
                if 'username_ref' in names:
                    position = names.index('username_ref')
                    usernames = self.vault.usernames(row[position] for row in values if row[position] is not None)
                rows = [JobsRow(names, row, self.vault, usernames) for row in values]
                if write and count > 0:
                    cursor.execute('UPDATE operacional.switch_update_jobs_runtime SET revisao=revisao+1 WHERE id=1')
                    if cursor.rowcount != 1:
                        raise SwitchJobsError('nao_inicializado')
                    if re.search(r'\bcredential_blob\s*=\s*NULL\b', query, re.I):
                        self._cleanup_needed = True
            if not self.explicit:
                self.commit()
            return Result(rows, count)
        except Exception as error:
            self.rollback()
            if isinstance(error, SwitchJobsError):
                raise
            raise SwitchJobsError('conflito' if getattr(error, 'sqlstate', None) in ('23505', '23503', '55P03', '40001', '40P01')
                                  else 'indisponivel') from None

    def executemany(self, query, parameters):
        own = not self.explicit
        if own:
            self.execute('BEGIN IMMEDIATE')
        try:
            total = sum(self.execute(query, row).rowcount for row in parameters)
            if own:
                self.commit()
            return Result(rowcount=total)
        except Exception:
            self.rollback()
            raise

    def commit(self):
        try:
            self._connection.commit()
            self.explicit = False
        except Exception:
            # Do not touch the vault: the server might have committed already.
            self.rollback()
            error = SwitchJobsError()
            error.commit_uncertain = True
            raise error from None
        if self._cleanup_needed:
            self._cleanup_needed = False
            self.cleanup_final_passwords()

    def cleanup_final_passwords(self):
        if self.explicit:
            raise SwitchJobsError('conflito')
        try:
            with self._connection.cursor() as cursor:
                self._begin(cursor, write=True)
                cursor.execute("SELECT id FROM operacional.switch_update_jobs WHERE credential_ref IS NULL "
                               "AND status IN ('completed','failed','cancelled','reviewed','needs_review')")
                refs = [reference(row[0], 'password') for row in cursor.fetchall()]
                self.vault.discard_passwords(refs)
            self._connection.commit()
            return True
        except Exception:
            self.rollback()
            # The SQL action has committed. Do not make callers delete firmware
            # or retry the action by reporting this cleanup failure as a write failure.
            LOGGER.warning('Limpeza DPAPI de senhas finais pendente; gravacao SQL ja confirmada.')
            return False

    def rollback(self):
        try:
            if self._connection is not None:
                self._connection.rollback()
        except Exception:
            pass
        self.explicit = False
        self._cleanup_needed = False

    def close(self):
        if not self.closed:
            self.closed = True
            self.rollback()
            if self._context is not None and self._connection is not None:
                # Even if rollback failed, never let a connection context manager
                # interpret close as successful work and attempt another commit.
                error = SwitchJobsError()
                try:
                    self._context.__exit__(SwitchJobsError, error, None)
                except Exception:
                    raise SwitchJobsError() from None
