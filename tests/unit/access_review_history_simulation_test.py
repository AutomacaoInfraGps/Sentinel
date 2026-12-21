from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from scripts.database import simulate_access_review_history as simulation
from services import access_review_history_repository as repository
from tests.unit.access_review_history_repository_test import sample


class AccessReviewHistorySimulationTest(unittest.TestCase):
    def setUp(self):
        from tests.unit.access_review_source_audit_test import AccessReviewSourceAuditTest
        fixture = AccessReviewSourceAuditTest(methodName='runTest')
        fixture.setUp()
        fixture.databases()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root

    def populate(self):
        value = sample()
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            row = value['jobs'][0]
            db.execute('INSERT INTO jobs(rowid,id,created,state,payload) VALUES (?,?,?,?,?)',
                       (row['admission_order'], row['id'], row['created'], row['state'], row['payload']))
            db.commit()
        with closing(sqlite3.connect(self.root / 'executions.sqlite3')) as db:
            db.execute('INSERT INTO audit_execution VALUES (?,?,?,?,?)', tuple(value['executions'][0].values()))
            db.commit()

    def test_source_schema_rowid_and_exact_raw_payload_survive_without_source_changes(self):
        self.populate()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        prepared = simulation.read_history(self.root)
        self.assertEqual(prepared.payload, sample())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})
        self.assertNotIn('PRIVATE', repr(prepared))
        summary = prepared.summary()
        self.assertEqual(summary['jobs_com_metadados_automate'], 1)
        self.assertEqual(summary['execucoes_com_job_por_id_exato'], 1)
        self.assertNotIn('PRIVATE', json.dumps(summary))
        self.assertNotIn(prepared.source_fingerprint, json.dumps(summary))

    def test_active_queue_and_missing_sources_never_become_empty_import(self):
        self.populate()
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.execute("UPDATE jobs SET state='running'")
            db.commit()
        with self.assertRaises(repository.AccessReviewHistoryError) as caught:
            simulation.read_history(self.root)
        self.assertEqual(caught.exception.code, 'fonte_ativa')
        (self.root / 'queue.sqlite3').unlink()
        with self.assertRaises(repository.AccessReviewHistoryError):
            simulation.read_history(self.root)

    def test_second_read_divergence_is_rejected(self):
        value, other = sample(), sample()
        other['jobs'][0]['payload'] += ' '
        with patch.object(simulation, '_read', side_effect=[value, other]):
            with self.assertRaises(repository.AccessReviewHistoryError) as caught:
                simulation.read_history(self.root)
        self.assertEqual(caught.exception.code, 'conflito')

    def test_declared_link_absence_is_not_repaired_or_rejected(self):
        self.populate()
        with closing(sqlite3.connect(self.root / 'executions.sqlite3')) as db:
            row = sample()['executions'][0]
            payload = json.loads(row['payload_json'])
            payload['execucao_id'] = 'unlinked-private'
            db.execute('UPDATE audit_execution SET execution_id=?,payload_json=?',
                       ('unlinked-private', json.dumps(payload)))
            db.commit()
        summary = simulation.read_history(self.root).summary()
        self.assertEqual(summary['execucoes_sem_job_por_id_exato'], 1)

    def test_wal_committed_history_is_included(self):
        self.populate()
        with closing(sqlite3.connect(self.root / 'queue.sqlite3')) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('UPDATE jobs SET created=created')
            db.commit()
            self.assertEqual(simulation.read_history(self.root).payload, sample())

    def test_cli_failure_is_sanitized(self):
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(simulation.main(['--root', str(self.root / 'missing')]), 1)
        self.assertNotIn('Traceback', output.getvalue())
        self.assertFalse(json.loads(output.getvalue())['postgresql_acessado'])


if __name__ == '__main__':
    unittest.main()
