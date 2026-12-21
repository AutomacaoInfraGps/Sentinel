import ast
from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import simulate_switch_update_jobs as simulation
from scripts.database import audit_switch_update_jobs_source as audit
from services import switch_update_jobs_repository as repository
from tests.unit.switch_update_jobs_repository_test import sample


class SwitchUpdateJobsSimulationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'fixture.sqlite3'
        tree = ast.parse((audit.ROOT / 'services/switch_update_v01/scheduler.py').read_text(encoding='utf-8'))
        with closing(sqlite3.connect(self.path)) as db:
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.strip().startswith('CREATE TABLE IF NOT EXISTS'):
                    db.execute(node.value)
            db.commit()

    def populate(self, payload=None):
        payload = payload or sample()
        with closing(sqlite3.connect(self.path)) as db:
            for group in ('jobs', 'attempts'):
                table = repository.SOURCE_TABLE[group]
                columns = audit.FIELDS[table]
                for record in payload[group]:
                    row = dict(record)
                    if group == 'jobs':
                        row.pop('username_ref')
                        row.pop('credential_ref')
                        row.update(username='TECHNICAL_USER_PRIVATE', credential_blob=None)
                    db.execute('INSERT INTO ' + table + ' (' + ','.join(columns) + ') VALUES (' +
                               ','.join('?' for _ in columns) + ')', tuple(row[key] for key in columns))
            if payload['attempts']:
                db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='switch_update_attempts'", (payload['last_attempt_id'],))
            db.commit()

    def test_real_schema_preserves_all_values_and_counter_but_not_plaintext_access_in_sql_model(self):
        self.populate()
        before = self.path.read_bytes()
        prepared = simulation.read_history(self.path)
        self.assertEqual(prepared.payload, sample())
        self.assertEqual(prepared.usernames, ((repository.reference('job-1', 'username'), 'TECHNICAL_USER_PRIVATE'),))
        self.assertNotIn('TECHNICAL_USER_PRIVATE', json.dumps(prepared.payload))
        self.assertNotIn('PRIVATE', repr(prepared))
        self.assertEqual(self.path.read_bytes(), before)

    def test_summary_does_not_expose_private_rows_bindings_or_full_source_fingerprint(self):
        self.populate()
        prepared = simulation.read_history(self.path)
        report = prepared.summary()
        self.assertEqual(report['agendamentos'], 1)
        self.assertEqual(report['tentativas'], 1)
        self.assertEqual(report['usuarios_tecnicos_a_proteger_no_dpapi'], 1)
        self.assertFalse(report['cofre_preparado_ou_validado'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertNotIn(prepared.source_fingerprint, json.dumps(report))

    def test_technical_user_and_messages_change_private_fingerprint_without_public_secret_verifier(self):
        self.populate()
        first = simulation.read_history(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE scheduled_updates SET username='OTHER_PRIVATE',message='OTHER_MESSAGE_PRIVATE'")
            db.commit()
        second = simulation.read_history(self.path)
        self.assertNotEqual(first.source_fingerprint, second.source_fingerprint)
        self.assertEqual(first.summary()['digest_carga'], second.summary()['digest_carga'])

    def test_any_active_job_blocks_initial_history_capture_without_changing_it(self):
        self.populate()
        for status in ('scheduled', 'running', 'needs_review'):
            with closing(sqlite3.connect(self.path)) as db:
                db.execute('UPDATE scheduled_updates SET status=?', (status,))
                db.commit()
            with self.assertRaises(repository.SwitchJobsError) as caught:
                simulation.read_history(self.path)
            self.assertEqual(caught.exception.code, 'fonte_ativa')

    def test_retained_dpapi_blob_is_not_loaded_dropped_or_exported(self):
        self.populate()
        secret = b'ENCRYPTED_PASSWORD_PRIVATE'
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE scheduled_updates SET credential_blob=?', (secret,))
            db.commit()
        with self.assertRaises(repository.SwitchJobsError) as caught:
            simulation.read_history(self.path)
        self.assertEqual(caught.exception.code, 'credenciais_pendentes')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT credential_blob FROM scheduled_updates').fetchone()[0], secret)

    def test_unbound_attempt_or_naive_date_blocks_capture(self):
        self.populate()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE switch_update_attempts SET schedule_id='UNKNOWN_PRIVATE'")
            db.commit()
        with self.assertRaises(repository.SwitchJobsError):
            simulation.read_history(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE switch_update_attempts SET schedule_id='job-1'")
            db.execute("UPDATE scheduled_updates SET scheduled_at_utc='2026-12-17T13:00:00'")
            db.commit()
        with self.assertRaises(repository.SwitchJobsError):
            simulation.read_history(self.path)

    def test_fixture_matching_rigel_counts_includes_cancelled_jobs_without_started_date(self):
        data = {'version': 1, 'jobs': [], 'attempts': [], 'drafts': [], 'last_attempt_id': 10}
        for index in range(10):
            job = sample()['jobs'][0]
            job.update(id='job-' + str(index), username_ref=repository.reference('job-' + str(index), 'username'),
                       status='cancelled' if index < 3 else 'completed' if index < 6 else 'failed',
                       started_at_utc=None if index < 3 else job['started_at_utc'],
                       attempt_count=0 if index < 3 else 2 if index < 6 else 1,
                       max_attempts=2)
            data['jobs'].append(job)
        for index in range(10):
            attempt = sample()['attempts'][0]
            attempt.update(id=index + 1, schedule_id='job-' + str(3 + index % 7),
                           attempt_number=1 if index < 7 else 2,
                           status='failed' if index < 7 else 'completed')
            data['attempts'].append(attempt)
        self.populate(data)
        report = simulation.read_history(self.path).summary()
        self.assertEqual(report['agendamentos'], 10)
        self.assertEqual(report['tentativas'], 10)
        self.assertEqual(report['estados_agendamentos'], {'cancelled': 3, 'completed': 3, 'failed': 4})
        self.assertEqual(report['estados_tentativas'], {'failed': 7, 'completed': 3})

    def test_cli_reports_failure_safely_and_never_creates_a_missing_database(self):
        missing = self.path.with_name('MISSING_PRIVATE.sqlite3')
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(simulation.main(['--database', str(missing)]), 1)
        self.assertFalse(missing.exists())
        self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
