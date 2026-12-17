"""Run the real three mirror writers and primary repository in one modeled transaction."""
from contextlib import contextmanager
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import timedelta
import json
import io
from pathlib import Path
import tempfile
import re
import unittest
from unittest.mock import patch

from services import unifi_observation_repository as repository
from services import unifi_observation_projection as projection
from services.regional_structure_repository import READ_SQL as REGIONAL_SQL
from scripts.database.import_ap_catalog import AP_COLUMNS, SITE_COLUMNS
from scripts.database.import_wlan_catalog import COLUMNS as WLAN_COLUMNS
from scripts.database import capture_ap_radio_catalog as capture, import_ap_radio_catalog as importer
from scripts.database import sync_ap_radio_catalog as radio_sync
from tests.unit.unifi_observation_source_test import sample, NOW
from tests.unit.unifi_observation_repository_test import Model, Cursor as NativeCursor, advance

KEYS = {'controladoras_unifi': ('id',), 'sites_unifi': ('controladora_id', 'id_origem'),
    'aps_unifi': ('controladora_id', 'mac'), 'sincronizacoes_aps': ('controladora_id', 'mac'),
    'wlans_unifi': ('controladora_id', 'site_id', 'id_origem'),
    'sincronizacoes_wlans': ('controladora_id', 'site_id', 'id_origem'),
    'fontes_radios_unifi': ('id',), 'recebimentos_radios_unifi': ('fonte_id', 'controladora_id', 'mac'),
    'configuracoes_radios_unifi': ('fonte_id', 'controladora_id', 'mac', 'nome_interface'),
    'estatisticas_radios_unifi': ('fonte_id', 'controladora_id', 'mac', 'nome_interface'),
    'sincronizacoes_radios_unifi': ('fonte_id',)}


class Database:
    def __init__(self):
        self.native = Model()
        self.payload = sample()
        self.regions = {'regionais': {'REG_PRIVATE': {'nome': 'PRIVATE_SITE'}}}
        self.tables = {table: [] for table in KEYS}
        self.tables['regionais'] = [{'codigo': 'REG_PRIVATE'}]
        self.tables['estrutura_regional_runtime'] = [{'version': 1, 'revisao': 12, 'estrutura': self.regions}]
        self.tables['controladoras_unifi'] = [{'id': 'sentinel_unifi_principal',
            'host': '192.0.2.15', 'porta': 8443}]
        old = advance(self.payload, seconds=-5)
        ap_snapshot = projection.aps.prepare_ap_snapshot(old, self.regions, NOW - timedelta(seconds=1))
        wlan_snapshot = projection.wlans.prepare_wlan_snapshot(old, self.regions, NOW - timedelta(seconds=1))
        self.tables['sites_unifi'] = [dict(zip((*SITE_COLUMNS, 'coletado_em'), row)) for row in ap_snapshot.sites]
        self.tables['aps_unifi'] = [dict(zip(AP_COLUMNS, row)) for row in ap_snapshot.catalog.aps]
        self.tables['wlans_unifi'] = [dict(zip(WLAN_COLUMNS, row)) for row in wlan_snapshot.catalog.rows]
        radio = importer.build_catalog(capture._encode(capture.capture_payload(
            json.dumps(old).encode(), NOW - timedelta(seconds=1))))
        for table, columns in importer.TABLE_COLUMNS.items():
            self.tables[table] = [dict(zip(columns, row)) for row in radio.rows[table]]
            if table != 'fontes_radios_unifi':
                for row in self.tables[table]:
                    row['presente_na_captura'] = True
        self.fail_table = self.corrupt_table = None
        self.fail_commit = False
        self.sql = []

    def state(self):
        return deepcopy((self.native.row, self.tables))

    @contextmanager
    def connection(self, *, read_only):
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT_ERROR')
        self.native.row = deepcopy(cursor.native.row)
        self.tables = deepcopy(cursor.tables)


class Cursor:
    def __init__(self, db, read_only):
        self.db = db
        self.native = NativeCursor(db.native, read_only)
        self.tables = deepcopy(db.tables)
        self.use_native, self.answer = False, []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def selected(self, table, sql, params):
        rows = self.tables[table]
        if ' WHERE ' not in sql:
            return rows
        terms = sql.split(' WHERE ', 1)[1].split(' AND ')
        index = 0
        for term in terms:
            if term.endswith('=ANY(%s)'):
                field = term.split('=')[0]
                value = params[index]
                index += 1
                rows = [row for row in rows if row.get(field) in value]
            elif term.endswith('=%s'):
                field = term.split('=')[0]
                value = params[index]
                index += 1
                rows = [row for row in rows if row.get(field) == value]
            elif term == 'presente_na_captura':
                rows = [row for row in rows if row.get(term)]
            else:
                raise AssertionError('Unsupported predicate')
        return rows

    def execute(self, sql, params=None):
        self.db.sql.append(sql)
        self.use_native = False
        if (sql.startswith('SET ') or sql.startswith('SELECT current_database()')
                or sql.startswith('SELECT pg_catalog.') or 'operacional.unifi_observation_runtime' in sql):
            self.use_native = True
            return self.native.execute(sql, params)
        if sql in (REGIONAL_SQL, REGIONAL_SQL + ' FOR SHARE'):
            self.answer = [(1, 12, deepcopy(self.db.regions))]
            return
        if sql.startswith('LOCK TABLE '):
            return
        if sql.startswith('SELECT pg_try_advisory_xact_lock'):
            self.answer = [(True,)]
            return
        match = re.match(r'SELECT (.+) FROM operacional\.(\w+)', sql)
        if match:
            fields, table = match.groups()
            rows = self.selected(table, sql, params)
            if fields == 'count(*)':
                self.answer = [(len(rows),)]
            elif fields == '*':
                self.answer = [tuple(row[key] for key in sorted(row)) for row in rows]
            else:
                columns = [field.replace('host(ip)', 'ip') for field in fields.split(',')]
                self.answer = [tuple(row.get(field) for field in columns) for row in rows]
            return
        match = re.match(r'INSERT INTO operacional\.(\w+)(?: AS \w+)? \(([^)]+)\)', sql)
        if match:
            table, fields = match.groups()
            if table == self.db.fail_table:
                raise RuntimeError('PRIVATE_SQL_ERROR')
            row = dict(zip(fields.split(','), params))
            if 'canal_valor' in row and row['canal_valor'] is not None:
                row['canal_valor'] = json.loads(row['canal_valor'])
            if table in radio_sync.RF_TABLES:
                row['presente_na_captura'] = True
            key = tuple(row[field] for field in KEYS[table])
            self.tables[table] = [old for old in self.tables[table]
                if tuple(old[field] for field in KEYS[table]) != key] + [row]
            if table == self.db.corrupt_table:
                if table == 'aps_unifi':
                    row['status'] = 'offline'
                elif table == 'wlans_unifi':
                    row['nome'] = 'PRIVATE_CORRUPT'
                else:
                    row['canal_valor'] = 99
            return
        match = re.match(r'UPDATE operacional\.(\w+)', sql)
        if match:
            table = match.group(1)
            if 'SET presente_na_captura=false' in sql:
                for row in self.tables[table]:
                    if row['fonte_id'] == params[0]:
                        row['presente_na_captura'] = False
            elif table != 'controladoras_unifi':
                raise AssertionError('Unsupported update')
            return
        raise AssertionError('Unexpected SQL')

    def fetchone(self):
        return self.native.fetchone() if self.use_native else self.answer[0] if self.answer else None

    def fetchall(self):
        return self.answer


class UniFiObservationAtomicProjectionTest(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.repo = repository.UniFiObservationRepository(connection_factory=self.db.connection)

    def initialize(self, verify=lambda: True):
        return self.repo.initialize(self.db.payload, verify_source=verify)

    def test_real_pipeline_initializes_all_domains_and_preserves_initial_rf_source(self):
        initial_source = deepcopy(self.db.tables['fontes_radios_unifi'])
        payload = deepcopy(self.db.payload)
        self.assertEqual(self.initialize().revision, 1)
        self.assertEqual(self.db.native.row[2], payload)
        self.assertEqual(self.db.tables['fontes_radios_unifi'], initial_source)
        self.assertEqual(len(self.db.tables['sincronizacoes_aps']), 1)
        self.assertEqual(len(self.db.tables['sincronizacoes_wlans']), 1)
        self.assertEqual(len(self.db.tables['sincronizacoes_radios_unifi']), 1)
        self.assertEqual(self.db.tables['aps_unifi'][0]['coletado_em'].isoformat(), payload['aps'][0]['coletado_em'])
        self.assertEqual(self.db.tables['wlans_unifi'][0]['nome'], payload['sites'][0]['wlans_configuradas'][0]['nome'])
        self.assertNotIn('PRIVATE', '\n'.join(self.db.sql))
        self.assertEqual(self.db.payload, payload)
        self.assertEqual(sum(sql.startswith('SET TRANSACTION ') for sql in self.db.sql), 1)

    def test_primary_readonly_audit_checks_all_three_mirrors_without_locks_or_writes(self):
        self.initialize()
        before = self.db.state()
        self.db.sql.clear()
        result = self.repo.read_validated()
        self.assertEqual(result.payload, self.db.payload)
        self.assertEqual(self.db.state(), before)
        self.assertIn('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY', self.db.sql)
        self.assertFalse(any('FOR SHARE' in sql or sql.startswith(('INSERT ', 'UPDATE ', 'LOCK TABLE '))
                             for sql in self.db.sql))
        original = deepcopy(self.db.tables)
        for table, field, value in (('aps_unifi', 'status', 'offline'),
                ('wlans_unifi', 'nome', 'PRIVATE_CORRUPT'),
                ('configuracoes_radios_unifi', 'canal_valor', 99)):
            self.db.tables = deepcopy(original)
            self.db.tables[table][0][field] = value
            with self.assertRaises(repository.UniFiObservationError):
                self.repo.read_validated()
        self.db.tables = original
        self.assertEqual(self.db.state(), before)

    def test_production_cli_load_and_readonly_verification_use_real_atomic_pipeline(self):
        from scripts.database import migrate_unifi_observation as migration
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2]) as directory:
            live, frozen = Path(directory) / 'live.json', Path(directory) / 'frozen.json'
            live.write_text(json.dumps(self.db.payload), encoding='utf-8')
            frozen.write_bytes(live.read_bytes())
            digest = migration.source.simulate(self.db.payload, now=NOW)['digest_carga']
            with patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'), \
                 patch.object(migration.source, 'SOURCE_PATH', live), \
                 patch.object(repository, 'UniFiObservationRepository', return_value=self.repo), \
                 patch('services.unifi_observation_storage.enabled', return_value=False), \
                 patch('scripts.database.migrate_vm_runtime.require_stopped_web'):
                with redirect_stdout(io.StringIO()) as output:
                    status = migration.main(['--apply', '--source', str(frozen), '--expected-digest', digest,
                        '--writers-stopped', '--runtime-account-confirmed'])
                self.assertEqual(status, 0, output.getvalue())
                self.assertTrue(json.loads(output.getvalue())['commit_executado'])
                before = self.db.state()
                with redirect_stdout(io.StringIO()) as output:
                    status = migration.main(['--check-database', '--verify-source', '--source', str(frozen)])
                self.assertEqual(status, 0, output.getvalue())
                self.assertTrue(json.loads(output.getvalue())['projecoes_normalizadas_conferidas'])
                self.assertEqual(self.db.state(), before)
    def test_failure_at_any_domain_verification_or_commit_rolls_back_everything(self):
        for failure in ('aps_unifi', 'wlans_unifi', 'configuracoes_radios_unifi', 'source', 'commit'):
            with self.subTest(failure=failure):
                self.setUp()
                before = self.db.state()
                self.db.fail_table = failure
                self.db.fail_commit = failure == 'commit'
                with self.assertRaises(repository.UniFiObservationError) as error:
                    self.initialize(verify=lambda: failure != 'source')
                self.assertEqual(self.db.state(), before)
                self.assertNotIn('PRIVATE', str(error.exception))

    def test_bad_final_readback_in_any_domain_cannot_confirm_raw_snapshot(self):
        for table in ('aps_unifi', 'wlans_unifi', 'configuracoes_radios_unifi'):
            with self.subTest(table=table):
                self.setUp()
                before = self.db.state()
                self.db.corrupt_table = table
                with self.assertRaises(repository.UniFiObservationError):
                    self.initialize()
                self.assertEqual(self.db.state(), before)

    def test_primary_save_advances_all_domains_and_stale_revision_preserves_them(self):
        self.initialize()
        data = advance(self.db.payload)
        data['aps'][0]['status'] = 'offline'
        data['aps'][0]['radios_nativos']['ap_online_declarado'] = False
        result = self.repo.save(data, expected_revision=1)
        self.assertEqual(result.revision, 2)
        self.assertEqual(self.db.tables['aps_unifi'][0]['status'], 'offline')
        before = self.db.state()
        with self.assertRaises(repository.UniFiObservationError):
            self.repo.save(self.db.payload, expected_revision=1)
        self.assertEqual(self.db.state(), before)

    def test_primary_view_reads_bindings_and_source_in_four_queries_without_per_ap_sql(self):
        self.initialize()
        self.db.sql.clear()
        snapshot, bindings = self.repo.read_projection()
        self.assertEqual(snapshot.payload, self.db.payload)
        self.assertEqual(bindings, {'site_1': 'REG_PRIVATE'})
        self.assertLessEqual(sum(sql.startswith('SELECT ') for sql in self.db.sql), 4)

    def test_primary_read_accepts_writer_trimmed_name_without_modifying_native_snapshot_or_binding(self):
        self.db.payload['sites'][0]['nome'] = '  PRIVATE_SITE  '
        self.db.payload['aps'][0]['site'] = '  PRIVATE_SITE  '
        self.initialize()
        before = self.db.state()
        self.assertEqual(self.db.tables['sites_unifi'][0]['nome'], 'PRIVATE_SITE')
        self.db.sql.clear()
        snapshot, bindings = self.repo.read_projection()
        self.assertEqual(snapshot.payload['sites'][0]['nome'], '  PRIVATE_SITE  ')
        self.assertEqual(bindings, {'site_1': 'REG_PRIVATE'})
        self.assertEqual(self.db.state(), before)
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) for sql in self.db.sql))
        self.db.tables['sites_unifi'][0]['nome'] = 'OTHER_SITE'
        with self.assertRaises(repository.UniFiObservationError):
            self.repo.read_projection()
        self.db.tables['sites_unifi'][0]['nome'] = 'PRIVATE_SITE'
        self.db.tables['sites_unifi'][0]['id_origem'] = 'OTHER_ID'
        with self.assertRaises(repository.UniFiObservationError):
            self.repo.read_projection()

    def test_mirror_newer_than_incoming_cannot_be_silently_skipped_by_primary_load(self):
        for table in ('aps_unifi', 'wlans_unifi'):
            with self.subTest(table=table):
                self.setUp()
                self.db.tables[table][0]['coletado_em'] = NOW - timedelta(seconds=1)
                before = self.db.state()
                with self.assertRaises(repository.UniFiObservationError):
                    self.initialize()
                self.assertEqual(self.db.state(), before)

    def test_actual_isolated_rehearsal_reverts_all_three_writers_and_preserves_fingerprints(self):
        from scripts.database import migrate_unifi_observation as migration
        database = 'sentinel_unifi_observation_rehearsal_20261217_100000_001'
        self.db.native.identity = (database, 'sentinel_collector', 5433)
        connections = []
        class RollbackConnection:
            autocommit = False
            def __init__(inner, *, read_only):
                inner.value = Cursor(self.db, read_only)
                inner.closed = inner.reverted = False
                connections.append(inner)
            def cursor(inner):
                return inner.value
            def rollback(inner):
                inner.reverted = True
            def close(inner):
                inner.closed = True
        repo = migration.rehearsal_repository(database, connection_factory=RollbackConnection)
        before = self.db.state()
        digest = migration.source.simulate(self.db.payload, now=NOW)['digest_carga']
        with patch.object(migration, 'read_bundle', return_value=self.db.payload):
            result = migration.rehearse(repo, None, digest)
        self.assertTrue(result['projecoes_normalizadas_conferidas'])
        self.assertTrue(result['rollback_confirmado'])
        self.assertEqual(self.db.state(), before)
        writing = [conn for conn in connections if conn.value.native.row is not None]
        self.assertEqual(len(writing), 1)
        self.assertEqual(len(writing[0].value.tables['sincronizacoes_radios_unifi']), 1)
        self.assertTrue(all(conn.closed and conn.reverted for conn in connections))


if __name__ == '__main__':
    unittest.main()
