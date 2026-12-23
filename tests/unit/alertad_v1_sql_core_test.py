"""Exercise shared rules against a transactional SQL transport double.

SQLite here is a temporary test engine, not the runtime implementation. Native
PostgreSQL behavior and permissions are checked separately on the Rigel isolate.
"""
import ast
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from scripts.database import rehearse_alertad_v1_core as rehearsal
from services import alertad_v1_sql_core as core
from services.alertad_v1_core_sql import METHODS, SQL_RULES

ROOT = Path(__file__).resolve().parents[2]
DBNAME = 'sentinel_alertad_v1_core_20261223_190000_001'


class SqlCursor:
    def __init__(self, db):
        self.db = db
        self.cursor = None
        self.fake = None

    def __enter__(self): return self
    def __exit__(self, *args):
        if self.cursor is not None:
            self.cursor.close()

    def execute(self, statement, parameters=()):
        self.fake = None
        if statement.startswith('SET '):
            return
        if statement.startswith('SELECT current_database()'):
            self.fake = [self.db.identity]
            return
        if not self.db.raw.in_transaction:
            self.db.raw.execute('BEGIN' if self.db.read_only else 'BEGIN IMMEDIATE')
        statement = statement.replace('operacional.', '').replace(' FOR UPDATE', '')
        statement = re.sub(r'%\((\w+)\)s', r':\1', statement).replace('%s', '?')
        statement = statement.replace('%%', '%')
        self.cursor = self.db.raw.execute(statement, parameters)

    @property
    def description(self):
        if self.cursor is None or not self.cursor.description:
            return None
        return [SimpleNamespace(name=column[0]) for column in self.cursor.description]

    @property
    def rowcount(self):
        return self.cursor.rowcount if self.cursor is not None else 0

    def fetchone(self):
        if self.fake is not None:
            return self.fake.pop(0) if self.fake else None
        return self.cursor.fetchone()

    def fetchall(self): return self.cursor.fetchall()


class SqlConnection:
    autocommit = False
    def __init__(self, path, *, read_only, identity=None, fail_commit=False, fail_rollback=False):
        self.raw = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.raw.create_collation('C', lambda a, b: (a > b) - (a < b))
        self.raw.create_function('translate', 3, lambda value, src, dst: value.translate(str.maketrans(src, dst)))
        self.raw.execute('PRAGMA foreign_keys=ON')
        self.raw.execute('PRAGMA query_only=' + ('ON' if read_only else 'OFF'))
        self.read_only = read_only
        self.identity = identity or (DBNAME, 'sentinel_collector', 5433)
        self.fail_commit, self.fail_rollback = fail_commit, fail_rollback
        self.closed = False

    def cursor(self): return SqlCursor(self)
    def commit(self):
        if self.fail_commit: raise ConnectionError('synthetic commit response loss')
        self.raw.commit()
    def rollback(self):
        if self.fail_rollback: raise ConnectionError('synthetic connection lost')
        self.raw.rollback()
    def close(self):
        self.raw.close()
        self.closed = True


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'synthetic.db'
        ddl = (ROOT / 'scripts/database/sql/058_alertad_v1_isolated_model.sql').read_text(encoding='utf-8')
        with closing(sqlite3.connect(self.path)) as db:
            db.create_collation('C', lambda a, b: (a > b) - (a < b))
            db.execute('PRAGMA journal_mode=WAL')
            for match in re.finditer(r'CREATE TABLE operacional\.(\w+)\s*\((.*?)\);', ddl, re.S):
                sql = 'CREATE TABLE ' + match.group(1) + '(' + match.group(2).replace('operacional.', '') + ')'
                db.execute(sql)
            db.execute('ALTER TABLE alertad_v1_state ADD COLUMN next_source_order bigint NOT NULL DEFAULT 1')
            db.commit()
        self.connections = []

    def factory(self, *, read_only, **kwargs):
        connection = SqlConnection(self.path, read_only=read_only, **kwargs)
        self.connections.append(connection)
        return connection

    def test_synthetic_core_scenarios_and_concurrent_connections(self):
        result = rehearsal.exercise(DBNAME, self.factory)
        self.assertTrue(all(result.values()))
        self.assertTrue(all(connection.closed for connection in self.connections))
        with closing(sqlite3.connect(self.path)) as db:
            db.create_collation('C', lambda a, b: (a > b) - (a < b))
            self.assertEqual(db.execute('SELECT count(*) FROM alertad_v1_events').fetchone(), (2,))
            self.assertEqual(db.execute("SELECT count(*) FROM alertad_v1_deliveries WHERE status='failed'").fetchone(), (2,))

    def test_closed_registry_matches_selected_business_method_queries(self):
        tree = ast.parse((ROOT / 'services/alertad_v1/src/alertad/persistence.py').read_text(encoding='utf-8'))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'EventStore')
        found = set()
        for method in cls.body:
            if not isinstance(method, ast.FunctionDef) or method.name not in METHODS:
                continue
            for node in ast.walk(method):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr not in ('execute', 'executemany'):
                    continue
                expression = node.args[0]
                if isinstance(expression, ast.Constant):
                    found.add(' '.join(expression.value.split()))
                else:
                    self.assertIsInstance(expression, ast.JoinedStr)
                    for condition in ('', 'WHERE resolved_at_utc IS NULL'):
                        query = ''.join(part.value if isinstance(part, ast.Constant) else condition for part in expression.values)
                        found.add(' '.join(query.split()))
        self.assertTrue(found <= set(SQL_RULES))
        from tools.manual.build_alertad_v1_core_sql import collect, render
        self.assertEqual(set(SQL_RULES), collect())
        self.assertEqual((ROOT / 'services/alertad_v1_core_sql.py').read_text(encoding='utf-8'), render())

    def test_unknown_sql_and_writes_in_read_scope_refused(self):
        connection = core.Connection(None, writable=False)
        with self.assertRaisesRegex(core.CoreError, 'consulta_fora_do_contrato'):
            connection.execute('DELETE FROM events')
        update = next(key for key in SQL_RULES if key.startswith('UPDATE '))
        with self.assertRaisesRegex(core.CoreError, 'escrita_em_leitura'):
            connection.execute(update)

    def test_wrong_database_and_mode_refused(self):
        for database in ('sentinel', 'aegis', 'sentinel_alertad_v1_rehearsal_20261223_190000_001'):
            with self.assertRaises(core.CoreError): core.IsolatedV1Core(database, connection_factory=self.factory)
        rehearsal.seed(DBNAME, self.factory)
        store = core.IsolatedV1Core(DBNAME, connection_factory=self.factory, database_mode='dry_run')
        with self.assertRaisesRegex(core.CoreError, 'modo_divergente'): store.event_count()
        store = core.IsolatedV1Core(DBNAME, connection_factory=lambda **kw: self.factory(**kw, identity=('sentinel','sentinel_collector',5433)))
        with self.assertRaisesRegex(core.CoreError, 'identidade_divergente'): store.event_count()
        self.assertTrue(all(connection.closed for connection in self.connections))

    def test_commit_uncertainty_is_not_retried_or_hidden_by_rollback_failure(self):
        rehearsal.seed(DBNAME, self.factory)
        before = len(self.connections)
        store = core.IsolatedV1Core(DBNAME, connection_factory=lambda **kw: self.factory(**kw, fail_commit=True, fail_rollback=True))
        with self.assertRaisesRegex(core.CoreError, 'commit_incerto'): store.event_count()
        self.assertEqual(len(self.connections), before + 1)
        self.assertTrue(self.connections[-1].closed)


if __name__ == '__main__':
    unittest.main()
