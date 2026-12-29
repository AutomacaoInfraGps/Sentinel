"""Worker-side directory/mailbox contracts, dedicated synthetic isolate only.

Web role separation, process ownership and actual worker integration remain pending.
No AD adapter, send client or production selector is created here.
"""
from contextlib import contextmanager
import re

from services.alertad_v2_capture_sql import CaptureSQLError, PostgresCaptureJournal, CONTROL, TABLE_CONTROL
from services.alertad_v2_effects_sql import EffectSQLPort
from services.alertad_v2_directory_queries import DIRECTORY, COMMANDS
from services.alertad_v2_schema import STORES
from services.alertad_v2.src.alertad_v2.directory_tasks import IntegratedDirectoryTasks
from services.alertad_v2.src.alertad_v2.mailbox import CommandMailbox

DATABASE = re.compile(r'sentinel_alertad_v2_(?:directory|publication|runtime|web)_[0-9]{8}_[0-9]{6}_[0-9]{3}')


class SQLTransactions:
    @contextmanager
    def _transaction(self):
        with self._connection.transaction():
            yield
            self._commit()

    def _commit(self):
        pass  # Failure-injection hook; outer PostgreSQL connection commits.

    def initialize_synthetic(self):
        port = self._connection
        kind, store = port.kind, STORES[port.kind]
        with port.session(write=True, initialized=False) as cursor:
            cursor.execute('SELECT 1 FROM ' + CONTROL + ' WHERE store_kind=%s', (kind,))
            if cursor.fetchone() is not None:
                raise CaptureSQLError('destino_nao_vazio')
            cursor.execute('SELECT 1 FROM ' + TABLE_CONTROL + ' WHERE store_kind=%s LIMIT 1', (kind,))
            if cursor.fetchone() is not None:
                raise CaptureSQLError('destino_nao_vazio')
            for name in store['tables']:
                cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + kind + '_' + name + ' LIMIT 1')
                if cursor.fetchone() is not None:
                    raise CaptureSQLError('destino_nao_vazio')
            cursor.execute('INSERT INTO ' + CONTROL + ' VALUES (%s,%s,%s,%s)',
                           (kind, store['application_id'], store['version'], 0))
            for name in store['tables']:
                cursor.execute('INSERT INTO ' + TABLE_CONTROL + ' VALUES (%s,%s,%s)', (kind, name, 0))


def port(database, factory, kind, catalog):
    if not isinstance(database, str) or DATABASE.fullmatch(database) is None:
        raise CaptureSQLError('destino_divergente')
    return EffectSQLPort(PostgresCaptureJournal(database, factory), kind=kind, queries=catalog,
                         read_limit=10000, batch_limit=10000)


class PostgresDirectoryTasks(SQLTransactions, IntegratedDirectoryTasks):
    def __init__(self, database, connection_factory):
        self._connection = port(database, connection_factory, 'directory', DIRECTORY)


class PostgresCommandMailbox(SQLTransactions, CommandMailbox):
    def __init__(self, database, connection_factory):
        self._connection = port(database, connection_factory, 'commands', COMMANDS)
