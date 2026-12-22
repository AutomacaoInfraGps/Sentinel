from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from services.switch_update_jobs_repository import READ_MARKER, SwitchJobsError
from services.switch_update_jobs_session import SwitchJobsSession, JobsRow, translate


class Vault:
    def __init__(self):
        self.prepared = []

    def prepare_job(self, *values):
        self.prepared.append(values)
        return 'user-ref', 'password-ref'

    def username(self, ref):
        return 'private-user'

    def password_blob(self, ref):
        return b'opaque-dpapi'

    def usernames(self, refs):
        return {ref: self.username(ref) for ref in refs}

    def discard_passwords(self, refs):
        self.discarded = tuple(refs)


class Connection:
    autocommit = False

    def __init__(self):
        self.events = []
        self.marker = (1, 1, 10)
        self.answer = []
        self.names = []
        self.fail_commit = False
        self.fail_write = False

    @contextmanager
    def cursor(self):
        cursor = SimpleNamespace(description=None, rowcount=0)

        def execute(sql, params=()):
            self.events.append((sql, tuple(params)))
            cursor.description = None
            if sql == READ_MARKER:
                cursor.rows = [] if self.marker is None else [self.marker]
            elif sql.startswith('SELECT') and 'operacional.switch_update_jobs' in sql:
                cursor.rows = list(self.answer)
                cursor.description = [SimpleNamespace(name=name) for name in self.names]
            elif sql.startswith(('UPDATE', 'INSERT', 'DELETE')):
                if self.fail_write:
                    raise RuntimeError('PRIVATE query data')
                cursor.rowcount = 1
        cursor.execute = execute
        cursor.fetchone = lambda: cursor.rows.pop(0) if cursor.rows else None
        cursor.fetchall = lambda: list(cursor.rows)
        yield cursor

    def commit(self):
        self.events.append(('commit', ()))
        if self.fail_commit:
            raise RuntimeError('PRIVATE')

    def rollback(self):
        self.events.append(('rollback', ()))


class SwitchJobsSessionTest(unittest.TestCase):
    def setUp(self):
        self.db = Connection()
        self.vault = Vault()

        @contextmanager
        def factory(**kwargs):
            yield self.db
        self.session = SwitchJobsSession(self.vault, connection_factory=factory,
                                         identity_validator=lambda c: self.db.events.append(('identity', ())))
        self.addCleanup(self.session.close)

    def test_translation_keeps_literals_and_bound_values(self):
        query = "SELECT * FROM scheduled_updates WHERE message='username ? 10%' AND owner=?"
        sql = translate(query, ('x',))
        self.assertIn("message='username ? 10%%'", sql)
        self.assertIn('owner=%s', sql)
        self.assertIn('operacional.switch_update_jobs', sql)
        self.assertNotIn('x', sql)

    def test_unsupported_sql_and_parameter_mismatch_are_rejected(self):
        for query in ('PRAGMA journal_mode=WAL', 'DELETE FROM unknown',
                      'SELECT * FROM scheduled_updates; DELETE FROM scheduled_updates',
                      'SELECT * FROM scheduled_updates WHERE id=?'):
            with self.subTest(query=query), self.assertRaises(SwitchJobsError):
                translate(query, ())

    def test_sql_delimiters_inside_messages_are_preserved_as_data(self):
        query = "UPDATE scheduled_updates SET message='reiniciou; verifique -- /* \"texto\" ? 10%' WHERE id=?"
        result = translate(query, ('j1',))
        self.assertIn("message='reiniciou; verifique -- /* \"texto\" ? 10%%'", result)
        self.assertTrue(result.endswith('WHERE id=%s'))

    def test_quotes_escaped_inside_literal_do_not_end_message(self):
        query = "UPDATE scheduled_updates SET message='it''s; still -- data' WHERE id=?"
        self.assertIn("message='it''s; still -- data'", translate(query, ('j1',)))

    def test_comments_multistatements_and_unterminated_literals_still_fail(self):
        for suffix in ("; DELETE FROM scheduled_updates", ' -- trailing comment',
                       ' /* comment */', " WHERE message='unterminated", ' WHERE "id"=1'):
            with self.subTest(suffix=suffix), self.assertRaises(SwitchJobsError):
                translate('SELECT * FROM scheduled_updates' + suffix, ())

    def test_actual_interrupted_recovery_sql_accepts_its_quoted_message(self):
        import ast
        from pathlib import Path
        from services.switch_update_v01 import scheduler
        tree = ast.parse(Path(scheduler.__file__).read_text(encoding='utf-8'))
        function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                        and n.name == 'recover_interrupted')
        query = next(n.value for n in ast.walk(function) if isinstance(n, ast.Constant)
                     and isinstance(n.value, str) and 'UPDATE scheduled_updates' in n.value)
        self.assertIn(';', query)
        sql = translate(query, ('2026-01-01T00:00:00+00:00',))
        self.assertIn("credential_ref = NULL", sql)
        self.assertIn(';', sql)

    def test_read_validates_identity_and_marker_then_commits_snapshot(self):
        self.db.answer, self.db.names = [(10,)], ['count']
        result = self.session.execute('SELECT COUNT(*) FROM scheduled_updates')
        self.assertEqual(result.fetchone()[0], 10)
        self.assertEqual(self.db.events[-1][0], 'commit')
        self.assertTrue(any('REPEATABLE READ, READ ONLY' in sql for sql, _ in self.db.events))
        self.assertFalse(any('pg_advisory' in sql for sql, _ in self.db.events))

    def test_explicit_transaction_holds_fence_until_commit(self):
        self.session.execute('BEGIN IMMEDIATE')
        self.session.execute('UPDATE scheduled_updates SET status=? WHERE id=?', ('running', 'j1'))
        self.assertFalse(any(sql == 'commit' for sql, _ in self.db.events))
        fence = next(i for i, (sql, _) in enumerate(self.db.events) if 'pg_advisory' in sql)
        update = next(i for i, (sql, _) in enumerate(self.db.events) if sql.startswith('UPDATE'))
        self.assertLess(fence, update)
        self.session.commit()
        self.assertEqual(self.db.events[-1][0], 'commit')

    def test_close_rolls_back_uncommitted_claim(self):
        self.session.execute('BEGIN IMMEDIATE')
        self.session.execute('UPDATE scheduled_updates SET status=? WHERE id=?', ('running', 'j1'))
        self.session.close()
        self.assertEqual(self.db.events[-1][0], 'rollback')
        self.assertFalse(any(sql == 'commit' for sql, _ in self.db.events))

    def test_close_never_invites_context_manager_to_commit(self):
        class Context:
            def __enter__(inner):
                return self.db

            def __exit__(inner, exc_type, exc_value, traceback):
                self.assertIs(exc_type, SwitchJobsError)
                self.assertIsInstance(exc_value, SwitchJobsError)
                return False
        session = SwitchJobsSession(self.vault, connection_factory=lambda **kwargs: Context())
        session.close()
        self.assertFalse(any(sql == 'commit' for sql, _ in self.db.events))

    def test_insert_sends_only_references_to_postgresql(self):
        self.session.execute('BEGIN IMMEDIATE')
        self.session.execute("INSERT INTO scheduled_updates (id,status,username,credential_blob) VALUES (?,'scheduled',?,?)",
                             ('j1', 'private-user', b'protected-password'))
        inserts = [(sql, params) for sql, params in self.db.events if sql.startswith('INSERT')]
        self.assertEqual(inserts[0][1], ('j1', 'user-ref', 'password-ref'))
        self.assertEqual(self.vault.prepared, [('j1', 'private-user', b'protected-password')])
        self.assertIn('username_ref,credential_ref', inserts[0][0])

    def test_failed_commit_preserves_prepared_credentials(self):
        self.session.execute('BEGIN IMMEDIATE')
        self.session.execute('INSERT INTO scheduled_updates (id,username,credential_blob) VALUES (?,?,?)',
                             ('j1', 'private-user', b'protected-password'))
        self.db.fail_commit = True
        with self.assertRaises(SwitchJobsError) as caught:
            self.session.commit()
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertEqual(len(self.vault.prepared), 1)
        self.assertFalse(self.session.explicit)
        self.assertTrue(caught.exception.commit_uncertain)

    def test_write_error_is_sanitized_and_transaction_rolled_back(self):
        self.db.fail_write = True
        with self.assertRaises(SwitchJobsError) as caught:
            self.session.execute('DELETE FROM firmware_drafts WHERE id=?', ('j1',))
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertEqual(self.db.events[-1][0], 'rollback')

    def test_uninitialized_marker_prevents_statement_and_vault_write(self):
        self.db.marker = None
        with self.assertRaises(SwitchJobsError) as caught:
            self.session.execute('INSERT INTO scheduled_updates (id,username,credential_blob) VALUES (?,?,?)',
                                 ('j1', 'private-user', b'protected-password'))
        self.assertEqual(caught.exception.code, 'nao_inicializado')
        self.assertEqual(self.vault.prepared, [])
        self.assertFalse(any(sql.startswith('INSERT') for sql, _ in self.db.events))

    def test_batch_is_one_transaction(self):
        self.session.executemany('DELETE FROM firmware_drafts WHERE id=?', [('a',), ('b',)])
        self.assertEqual(sum(sql == 'commit' for sql, _ in self.db.events), 1)
        self.assertEqual(sum('pg_advisory' in sql for sql, _ in self.db.events), 1)

    def test_password_removal_happens_after_commit_and_new_fenced_final_state_proof(self):
        self.db.answer, self.db.names = [('j1',)], ['id']
        self.session.execute("UPDATE scheduled_updates SET status='cancelled',credential_blob=NULL WHERE id=?", ('j1',))
        self.assertEqual(self.vault.discarded, ('sentinel/switch-updates/job/j1/password',))
        commits = [i for i, (sql, _) in enumerate(self.db.events) if sql == 'commit']
        proof = next(i for i, (sql, _) in enumerate(self.db.events)
                     if sql.startswith('SELECT id') and 'credential_ref IS NULL' in sql)
        self.assertLess(commits[0], proof)
        self.assertEqual(sum('pg_advisory' in sql for sql, _ in self.db.events), 2)

    def test_cancel_rollback_never_deletes_password(self):
        self.session.execute('BEGIN IMMEDIATE')
        self.session.execute('UPDATE scheduled_updates SET credential_blob=NULL WHERE id=?', ('j1',))
        self.session.rollback()
        self.assertFalse(hasattr(self.vault, 'discarded'))

    def test_cleanup_failure_does_not_report_committed_sql_action_as_failed(self):
        self.vault.discard_passwords = Mock(side_effect=RuntimeError('PRIVATE'))
        with self.assertLogs('services.switch_update_jobs_session', level='WARNING') as log:
            result = self.session.execute('UPDATE scheduled_updates SET credential_blob=NULL WHERE id=?', ('j1',))
        self.assertEqual(result.rowcount, 1)
        self.assertNotIn('PRIVATE', str(log.output))
        self.assertTrue(any(sql == 'commit' for sql, _ in self.db.events))

    def test_usernames_resolved_as_one_query_local_batch(self):
        self.db.answer = [('j1', 'ref1', None), ('j2', 'ref2', None)]
        self.db.names = ['id', 'username_ref', 'credential_ref']
        self.vault.usernames = Mock(wraps=self.vault.usernames)
        self.vault.password_blob = Mock(side_effect=AssertionError('should not decrypt'))
        rows = self.session.execute('SELECT * FROM scheduled_updates').fetchall()
        self.assertEqual([row['username'] for row in rows], ['private-user', 'private-user'])
        self.vault.usernames.assert_called_once()
        self.vault.password_blob.assert_not_called()

    def test_rows_preserve_dictionary_and_positional_contract(self):
        row = JobsRow(('id', 'username_ref', 'credential_ref'), ('j1', 'user-ref', 'password-ref'), self.vault)
        self.assertEqual(row[0], 'j1')
        self.assertEqual(dict(row), {'id': 'j1', 'username': 'private-user', 'credential_blob': b'opaque-dpapi'})
        self.assertNotIn('private', repr(row))
        empty = JobsRow(('username_ref', 'credential_ref'), (None, None), self.vault)
        self.assertEqual(dict(empty), {'username': '', 'credential_blob': None})


if __name__ == '__main__':
    unittest.main()
