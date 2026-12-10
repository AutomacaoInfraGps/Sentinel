"""Static migration contract checks; does not connect to PostgreSQL."""
from pathlib import Path
import re
import unittest


SQL = (Path(__file__).resolve().parents[2] / 'scripts/database/sql/029_server_connectivity_catalog.sql').read_text(encoding='utf-8')
SYNC_SQL = (Path(__file__).resolve().parents[2] / 'scripts/database/sql/030_server_connectivity_sync.sql').read_text(encoding='utf-8')


class ConnectivitySchemaTests(unittest.TestCase):
    def test_instance_guard_and_atomic_migration(self):
        for expected in ('\\set ON_ERROR_STOP on', "current_database() <> 'sentinel'",
                         'inet_server_port() IS DISTINCT FROM 5433',
                         'E:/Sentinel/PostgreSQL/data', "SET LOCAL lock_timeout = '5s'",
                         "SET LOCAL statement_timeout = '30s'", 'SET LOCAL ROLE sentinel_owner;'):
            self.assertIn(expected, SQL)
        self.assertEqual(SQL.count('BEGIN;'), 1)
        self.assertTrue(SQL.rstrip().endswith('COMMIT;'))

    def test_separate_provenance_and_observations_without_changing_catalog(self):
        self.assertEqual(SQL.count('CREATE TABLE '), 2)
        self.assertIn('CREATE TABLE operacional.fontes_conectividade_servidores', SQL)
        self.assertIn('CREATE TABLE operacional.conectividade_servidores', SQL)
        self.assertIn('REFERENCES operacional.servidores(codigo_regional, id_origem)', SQL)
        self.assertIn('PRIMARY KEY (fonte_id, codigo_regional, id_origem)', SQL)
        self.assertIn('UNIQUE (fonte_id, ip)', SQL)
        for forbidden in ('ALTER TABLE', 'INSERT INTO', 'UPDATE operacional.', 'DELETE FROM', 'DROP ', 'TRUNCATE '):
            self.assertNotIn(forbidden, SQL)

    def test_privileges_are_restricted_and_insert_only(self):
        self.assertIn('CREATE ROLE sentinel_servidores_conectividade_reader NOLOGIN;', SQL)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_collector;', SQL)
        self.assertIn('TO sentinel_servidores_conectividade_reader;', SQL)
        self.assertIn('TO sentinel_collector;', SQL)
        grants = re.findall(r'GRANT\s+.*?;', SQL, re.DOTALL)
        self.assertEqual(len(grants), 3)
        self.assertFalse(any(re.search(r'\b(UPDATE|DELETE|ALL)\b', grant) for grant in grants))
        self.assertFalse(any('TO sentinel_api' in grant or 'TO sentinel_reader' in grant for grant in grants))

    def test_attempt_and_previous_confirmation_are_separate(self):
        for expected in ('tentativa_em timestamptz NOT NULL', 'confirmada boolean NOT NULL',
                         'status_ultimo_confirmado varchar(7)', 'ultima_confirmacao_em timestamptz',
                         'CHECK (tentativa_em <= capturado_em)', 'CHECK (ultima_confirmacao_em <= tentativa_em)',
                         'CHECK ((status_ultimo_confirmado IS NULL) = (ultima_confirmacao_em IS NULL))',
                         'CHECK (NOT confirmada OR (', 'erro_coleta_codigo IS NULL',
                         'snapshot_atomico boolean NOT NULL DEFAULT false CHECK (NOT snapshot_atomico)'):
            self.assertIn(expected, SQL)
        self.assertNotIn("DEFAULT 'offline'", SQL)
        self.assertNotIn("DEFAULT 'online'", SQL)

    def test_finite_times_duration_and_whitelisted_error_codes(self):
        self.assertIn('isfinite(capturado_em)', SQL)
        self.assertIn('isfinite(tentativa_em)', SQL)
        self.assertIn('isfinite(ultima_confirmacao_em)', SQL)
        self.assertIn("< 'Infinity'::double precision", SQL)
        self.assertIn('duracao_ultima_verificacao_segundos >= 0', SQL)
        self.assertIn("'erro_execucao_ping', 'resposta_ping_nao_reconhecida'", SQL)
        self.assertNotIn('hardware', SQL)
        self.assertNotIn('password', SQL)


class ConnectivitySyncSchemaTests(unittest.TestCase):
    def test_same_instance_guard_transaction_and_timeouts(self):
        for expected in ('\\set ON_ERROR_STOP on', "current_database() <> 'sentinel'",
                         'inet_server_port() IS DISTINCT FROM 5433',
                         'E:/Sentinel/PostgreSQL/data', "SET LOCAL lock_timeout = '5s'",
                         "SET LOCAL statement_timeout = '30s'", 'SET LOCAL ROLE sentinel_owner;'):
            self.assertIn(expected, SYNC_SQL)
        self.assertEqual(SYNC_SQL.count('BEGIN;'), 1)
        self.assertTrue(SYNC_SQL.rstrip().endswith('COMMIT;'))

    def test_existing_rows_preserved_and_marked_present(self):
        self.assertIn('ADD COLUMN presente_na_captura boolean NOT NULL DEFAULT true', SYNC_SQL)
        self.assertIn('ADD COLUMN atualizado_em timestamptz CHECK (isfinite(atualizado_em))', SYNC_SQL)
        for forbidden in ('UPDATE operacional.', 'DELETE FROM', 'INSERT INTO', 'TRUNCATE ', 'DROP TABLE',
                          'ALTER TABLE operacional.servidores ', 'ALTER TABLE operacional.regionais ',
                          'ALTER TABLE operacional.fontes_conectividade_servidores'):
            self.assertNotIn(forbidden, SYNC_SQL)

    def test_current_ip_uniqueness_replaces_global_constraint_atomically(self):
        self.assertIn('DROP CONSTRAINT conectividade_servidores_fonte_id_ip_key;', SYNC_SQL)
        self.assertIn('CREATE UNIQUE INDEX conectividade_servidores_ip_presente_uidx', SYNC_SQL)
        self.assertIn('(fonte_id, ip) WHERE presente_na_captura;', SYNC_SQL)
        self.assertLess(SYNC_SQL.index('ADD COLUMN presente_na_captura'), SYNC_SQL.index('DROP CONSTRAINT'))
        self.assertLess(SYNC_SQL.index('CREATE UNIQUE INDEX'), SYNC_SQL.index('COMMIT;'))

    def test_empty_marker_contains_provenance_not_fake_initial_sync(self):
        self.assertEqual(SYNC_SQL.count('CREATE TABLE '), 1)
        self.assertIn('CREATE TABLE operacional.sincronizacoes_conectividade_servidores', SYNC_SQL)
        self.assertIn('REFERENCES operacional.fontes_conectividade_servidores(id)', SYNC_SQL)
        for field in ('cadastro_sha256', 'observacoes_origem_sha256', 'projecao_sha256', 'digest_carga',
                      'quantidade_servidores', 'snapshot_atomico', 'capturado_em'):
            self.assertIn(field, SYNC_SQL)
        self.assertNotIn('INSERT INTO', SYNC_SQL)

    def test_privileges_limited_to_sync_tables_and_no_delete(self):
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_collector;', SYNC_SQL)
        self.assertIn('TO sentinel_servidores_conectividade_reader;', SYNC_SQL)
        self.assertIn('GRANT UPDATE ON operacional.conectividade_servidores TO sentinel_collector;', SYNC_SQL)
        grants = re.findall(r'GRANT\s+.*?;', SYNC_SQL, re.DOTALL)
        self.assertEqual(len(grants), 3)
        for grant in grants:
            self.assertNotIn('DELETE', grant)
            self.assertNotIn('TO sentinel_reader', grant)
            self.assertNotIn('TO sentinel_api', grant)
            self.assertNotIn('operacional.servidores ', grant)
            self.assertNotIn('operacional.fontes_conectividade_servidores', grant)


if __name__ == '__main__':
    unittest.main()
