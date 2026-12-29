from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from services import alertad_v2_capture_sql as core
from services.alertad_v2_effects_sql import PostgresIntegratedEffects
from services.alertad_v2_directory_sql import PostgresDirectoryTasks, PostgresCommandMailbox
from services.alertad_v2_publication_sql import PostgresPublication, PREFIX
from services.alertad_v2_projection_source import ALERT_MONTHS, EXPIRY_MONTHS, ReadStore
from scripts.database import rehearse_alertad_v2_publication as proof
from tests.unit import alertad_v2_capture_core_test as fixtures
from tools.manual import build_alertad_v2_projection_queries as build

DATABASE = 'sentinel_alertad_v2_publication_20261229_120000_001'


class Cursor(fixtures.Cursor):
    def execute(self, sql, params=()):
        # Explicit SQLite transport double, not proof of PostgreSQL syntax/permissions.
        if sql.startswith(ALERT_MONTHS):
            sql = sql.replace("to_char(occurred_at::timestamptz AT TIME ZONE INTERVAL '-03:00','YYYY-MM')", 'month_brasilia(occurred_at)')
        if sql.startswith(EXPIRY_MONTHS):
            sql = sql.replace("CROSS JOIN LATERAL json_array_elements(n.payload_json::json->'accounts') item",
                              "CROSS JOIN json_each(n.payload_json,'$.accounts') iterator")
            sql = sql.replace("json_typeof(item->'expired_days')='number'", "json_type(iterator.value,'$.expired_days') IN ('integer','real')")
            sql = sql.replace("(item->>'expired_days') ~ '^[0-9]+$'", "regexp('^[0-9]+$',iterator.value->>'expired_days')")
            sql = sql.replace('item->>', 'iterator.value->>').replace('::numeric', '')
        super().execute(sql, params)


class Connection(fixtures.Connection):
    def __init__(self, path):
        super().__init__(path, database=DATABASE)
        self.raw.create_function('month_brasilia', 1, lambda value:
            datetime.fromisoformat(value).astimezone(proof.rules.BRASILIA).strftime('%Y-%m'))
        self.raw.create_function('regexp', 2, lambda pattern, value: bool(re.fullmatch(pattern, str(value))))
        self.raw.create_function('octet_length', 1, lambda value: len(value.encode('utf-8')))
        self.raw.create_function('jsonb_typeof', 1, lambda value: 'object' if isinstance(json.loads(value), dict) else 'other')

    def cursor(self):
        return Cursor(self)


class PublicationSQLTests(unittest.TestCase):
    def setUp(self):
        fixtures.CaptureCoreTests.setUp(self)
        self.factory = lambda: Connection(self.dest)
        ddl = (Path(__file__).resolve().parents[2]/'scripts/database/sql/068_alertad_v2_publication.sql').read_text(encoding='utf-8')
        with self.factory() as connection:
            for name, body in re.findall(r'CREATE TABLE ([\w.]+)\s*\((.*?)\);', ddl, re.S):
                connection.raw.execute('CREATE TABLE '+name.replace('operacional.','')+' ('+
                    body.replace('operacional.','').replace('::jsonb','')+')')
            connection.raw.execute('INSERT INTO alertad_v2_publication_metadata VALUES (1,1094996018,1)')
        self.journal = core.PostgresCaptureJournal(DATABASE, self.factory)
        self.journal.initialize_synthetic()
        PostgresIntegratedEffects(DATABASE, self.factory).initialize_synthetic()
        PostgresDirectoryTasks(DATABASE, self.factory).initialize_synthetic()
        PostgresCommandMailbox(DATABASE, self.factory).initialize_synthetic()
        self.store = PostgresPublication(DATABASE, self.factory)

    def initialize(self):
        self.store.replace_scope(proof.SCOPE, expected_revision=0)
        for component in ('runtime', 'directory', 'publication'):
            self.store.put_health(component, proof.health_payload(component), expected_revision=0)

    def test_native_harness_matches_panel_notifications_and_pages_with_explicit_transport_double(self):
        result = proof.exercise(DATABASE, self.factory, check_contention=False)
        self.assertTrue(result['painel_sino_e_resumos_conferem_com_referencia'])
        self.assertFalse(result['disputa_e_snapshot_postgresql_conferidos'])

    def test_catalog_matches_renderer_and_rejects_other_queries_and_stores(self):
        self.assertEqual(build.generated(), build.OUTPUT.read_text(encoding='utf-8'))
        self.initialize()
        with self.store.source() as source:
            for statement in ('DELETE FROM accounts', 'SELECT * FROM capture_events', 'SELECT * FROM notices'):
                with self.assertRaises(core.CaptureSQLError):
                    ReadStore(source.cursor, 'effects').execute(statement)

    def test_sql_publication_never_opens_legacy_files_or_creates_sqlite(self):
        self.initialize()
        with (patch('services.alertad_v2.src.alertad_v2.web_projection.read_database', side_effect=AssertionError('no SQLite')),
             patch('services.alertad_v2.src.alertad_v2.web_projection.read_health', side_effect=AssertionError('no health file')),
             patch('services.alertad_v2.src.alertad_v2.web_projection.Path.exists', side_effect=AssertionError('no local probe'))):
            self.assertEqual(self.store.publish(now=proof.NOW), 1)
            self.assertEqual(len(self.store.read(now=proof.NOW)['accounts']), 2)

    def test_scope_cas_and_rollback_preserve_versions_and_admission_order(self):
        self.initialize()
        before = self.store.prepare(now=proof.NOW)
        with self.assertRaises(core.CaptureSQLError):
            self.store.replace_scope(proof.SCOPE, expected_revision=0)
        with patch.object(self.store, '_before_commit', side_effect=RuntimeError('synthetic')):
            with self.assertRaises(core.CaptureSQLError):
                self.store.replace_scope(proof.SCOPE, expected_revision=1)
        with self.store.source() as source:
            self.assertEqual(source.scope_revision, 1)
            self.assertEqual(list(source.scope.accounts), [proof.SID, proof.SECOND])
            source.cursor.execute('SELECT count(*) FROM '+PREFIX+'scope_versions')
            self.assertEqual(source.cursor.fetchone(), (1,))
        self.assertEqual(self.store.prepare(now=proof.NOW), before)

    def test_older_heartbeat_and_stale_revision_cannot_overwrite_other_components(self):
        self.initialize()
        with self.assertRaises(core.CaptureSQLError) as error:
            self.store.put_health('runtime', proof.health_payload('runtime', proof.NOW-timedelta(seconds=1)), expected_revision=1)
        self.assertEqual(error.exception.code, 'heartbeat_antigo')
        with self.assertRaises(core.CaptureSQLError):
            self.store.put_health('directory', proof.health_payload('directory'), expected_revision=0)
        self.store.put_health('directory', dict(proof.health_payload('directory'), query_active=True), expected_revision=1)
        with self.store.source() as source:
            body = source.health(now=proof.NOW)
            self.assertTrue(body['directory']['query_active'])
            self.assertEqual(body['lane_captured_entries'], {'recent': 10, 'recovery': 3})

    def test_oversized_and_invalid_scope_does_not_open_sql_or_expand_access(self):
        with patch.object(self.store.journal, 'factory', side_effect=AssertionError('no SQL')):
            for invalid in ({}, dict(proof.SCOPE, contas=[]), dict(proof.SCOPE, extra='x'*5_000_001)):
                with self.assertRaises(ValueError):
                    self.store.replace_scope(invalid, expected_revision=0)
        with self.assertRaises(core.CaptureSQLError):
            PostgresPublication('sentinel', self.factory)

    def test_monthly_aggregates_preserve_brasilia_boundary_and_distinct_expiry_identity(self):
        self.initialize()
        # UTC 01:00 on August 1 still belongs to July in Brasilia.
        with self.journal._cursor(write=True, resource='effects') as cursor:
            for order, occurrence in enumerate(('2026-08-01T01:00:00+00:00', '2026-08-01T04:00:00+00:00'), 1):
                cursor.execute('INSERT INTO '+PREFIX+'effects_alerts VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                    (order, 'month-'+str(order), proof.SID, 'critical', occurrence, occurrence, 3, 0))
        tasks = PostgresDirectoryTasks(DATABASE, self.factory)
        with tasks._transaction():
            tasks._notice('month-direct', proof.SID, 'password_expired', 'teams', '2026-12-01', 'cycle', 9)
            tasks._notice('month-summary', 'expiry-summary', 'password_expired_summary', 'teams', '2026-12-01', '2026-12-01', None,
                {'accounts': [{'account': proof.SID, 'cycle': 'cycle', 'expired_days': 9},
                              {'account': proof.SID, 'cycle': 'ignored-float', 'expired_days': 9.5}]})
        with self.store.source() as source:
            months = [dict(row) for row in source.alert_months('2026-07-01')]
            self.assertEqual({row['month']: row['total'] for row in months}, {'2026-07': 1, '2026-08': 1})
            expiry = [dict(row) for row in source.expiry_months('2026-07-01')]
            self.assertEqual(expiry, [{'account': proof.SID, 'month': '2026-12', 'total': 1}])


if __name__ == '__main__':
    unittest.main()
