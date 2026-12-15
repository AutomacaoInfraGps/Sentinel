"""Firewall reader stays opt-in, validates every field and never starts integrations."""

from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_firewall_reader as audit
from services import firewall_reader as reader
from services import operational_postgres
from tests.unit.operational_firewall_postgres_audit_test import payload


class FirewallReaderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / 'read.json'
        self.cache = Path(temporary.name) / 'cache.json'
        self.status = Path(temporary.name) / 'status.json'
        self.payload = payload()
        self.prepare()
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.config), patch.object(reader, 'CACHE_PATH', self.cache),
            patch.object(reader, '_snapshot', {}), patch.object(reader, '_loaded_at', None),
            patch.object(reader, 'STATUS_PATH', self.status), patch.object(reader, '_read_counts', {'postgresql': 0, 'cache_local': 0}),
            patch.object(reader, '_last_projection', None), patch.object(reader, '_worker', None),
            patch.object(reader, '_surface_reads', {}),
            patch.object(reader, 'monotonic', return_value=100.0), patch.object(reader, '_now', return_value=self.now),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self):
        self.publication = reader.prepare_cache_snapshot(self.payload)
        self.rows = [(*row[:11], True) for row in self.publication.firewalls]
        self.licenses = [(row[1], *license, True) for row in self.publication.firewalls for license in row[11]]
        self.marker = (self.publication.published_at, self.publication.digest)
        self.now = self.publication.published_at + timedelta(minutes=1)
        self.snapshot = reader.prepare_snapshot(self.publication, self.rows, self.licenses, self.marker, self.now)
        self.record = self.payload['firewalls_por_regional']['REG_PRIVATE'][0]

    def enable(self):
        self.config.write_text('{"enabled":true}', encoding='utf-8-sig')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertTrue(reader.refresh())

    def check(self, **changes):
        return reader.prepare_snapshot(
            changes.get('publication', self.publication), changes.get('rows', self.rows),
            changes.get('licenses', self.licenses), changes.get('marker', self.marker), changes.get('now', self.now))

    def test_default_lookup_does_not_read_flag_open_sql_write_files_or_start_threads(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(reader.threading, 'Thread') as thread:
            self.assertIsNone(reader.lookup(self.record, regional='REG_PRIVATE'))
        enabled.assert_not_called()
        fetch.assert_not_called()
        thread.assert_not_called()
        self.assertEqual(list(self.config.parent.iterdir()), [])

    def test_flag_requires_boolean_true_and_refuses_other_hosts_hml_and_typos(self):
        for machine, mode, value in (
            ('OTHER', 'production', '{"enabled":true}'), ('RIGEL', 'hml', '{"enabled":true}'),
            ('RIGEL', 'prodution', '{"enabled":true}'), ('RIGEL', 'production', '{"enabled":"true"}'),
            ('RIGEL', 'production', '{}'), ('RIGEL', 'production', 'invalid'),
        ):
            self.config.write_text(value)
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                self.assertFalse(reader.enabled())
                self.assertFalse(reader.refresh())
            fetch.assert_not_called()
        self.enable()
        self.assertTrue(reader.enabled())

    def test_fetch_checks_runtime_before_cache_credentials_and_driver(self):
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(Path, 'read_text') as read, patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.FirewallReadError) as error:
                reader.fetch_snapshot()
        self.assertEqual(error.exception.code, 'contexto_nao_autorizado')
        read.assert_not_called()
        connect.assert_not_called()

    def test_exact_rows_are_scoped_by_serial_and_regional_not_by_ip_or_name(self):
        self.load()
        self.assertEqual(set(self.snapshot), {('REG_PRIVATE', 'SERIAL_PRIVATE')})
        for changes, code in (({'serial': None}, 'REG_PRIVATE'), ({'serial': 'OTHER'}, 'REG_PRIVATE'),
                              ({'serial': True}, 'REG_PRIVATE'), ({}, 'REG_OTHER'), ({}, None),
                              ({'regional': 'REG_OTHER'}, 'REG_PRIVATE'),
                              ({'codigo_regional': 'REG_OTHER'}, 'REG_PRIVATE')):
            self.assertIsNone(reader.lookup(dict(self.record, **changes), regional=code))
        self.assertEqual(reader.lookup(dict(self.record, serial='serial_private'), regional='REG_PRIVATE')['serial'], 'SERIAL_PRIVATE')

    def test_lookup_copies_nested_license_evidence_without_exposing_original_secrets(self):
        self.load()
        result = reader.lookup(self.record, regional='REG_PRIVATE')
        self.assertNotIn('password', result)
        result['firmware'] = 'changed'
        result['licencas'][0]['status'] = 'changed'
        again = reader.lookup(self.record, regional='REG_PRIVATE')
        self.assertEqual(again['firmware'], '7.4.13')
        self.assertEqual(again['licencas'][0]['status'], 'registered')

    def test_equal_counts_and_marker_cannot_hide_firewall_field_or_binding_divergence(self):
        for index, value in ((0, 'REG_OTHER'), (4, '192.0.2.99'), (6, 'OTHER'), (8, 'offline'), (9, 'offline')):
            row = list(self.rows[0])
            row[index] = value
            with self.assertRaises(reader.FirewallReadError) as error:
                self.check(rows=[tuple(row)])
            self.assertEqual(error.exception.code, 'conteudo_divergente')

    def test_expiry_flags_days_previous_evidence_and_origin_must_all_match(self):
        for index, value in ((3, 'expired'), (4, 'OTHER'), (6, None), (7, 1), (9, False),
                              (10, True), (11, True), (12, True), (14, 'OTHER')):
            row = list(self.licenses[0])
            row[index] = value
            with self.assertRaises(reader.FirewallReadError) as error:
                self.check(licenses=[tuple(row)])
            self.assertEqual(error.exception.code, 'conteudo_divergente')

    def test_marker_requires_both_timestamp_and_digest(self):
        for marker in (None, (self.marker[0], 'a' * 64), (self.marker[0] - timedelta(seconds=1), self.marker[1])):
            with self.assertRaises(reader.FirewallReadError) as error:
                self.check(marker=marker)
            self.assertEqual(error.exception.code, 'marcador_divergente')

    def test_missing_or_extra_present_rows_do_not_replace_known_inventory(self):
        extra = list(self.rows[0])
        extra[1] = 'EXTRA'
        for changes in ({'rows': []}, {'licenses': []}, {'rows': self.rows + [tuple(extra)]}):
            with self.assertRaises(reader.FirewallReadError) as error:
                self.check(**changes)
            self.assertEqual(error.exception.code, 'conteudo_divergente')

    def test_historical_rows_are_validated_but_never_adopted_as_current(self):
        historical = list(self.rows[0])
        historical[1], historical[-1] = 'HISTORICAL', False
        license = list(self.licenses[0])
        license[0], license[-1] = 'HISTORICAL', False
        self.assertEqual(self.check(rows=self.rows + [tuple(historical)], licenses=self.licenses + [tuple(license)]), self.snapshot)

    def test_duplicate_identity_invalid_presence_and_naive_sql_dates_fail_closed(self):
        naive = list(self.rows[0])
        naive[7] = naive[7].replace(tzinfo=None)
        for changes in ({'rows': self.rows * 2}, {'licenses': self.licenses * 2},
                        {'rows': [tuple(naive)]}, {'rows': [(*self.rows[0][:-1], 1)]}):
            with self.assertRaises(reader.FirewallReadError) as error:
                self.check(**changes)
            self.assertEqual(error.exception.code, 'estrutura_invalida')

    def test_future_publication_or_observation_and_naive_validation_clock_are_rejected(self):
        for now, code in ((self.now.replace(tzinfo=None), 'data_invalida'),
                          (self.publication.published_at - timedelta(seconds=1), 'publicacao_futura')):
            with self.assertRaises(reader.FirewallReadError) as error:
                self.check(now=now)
            self.assertEqual(error.exception.code, code)
        self.record['ultima_verificacao'] = '2026-12-08T18:00:00Z'
        publication = reader.prepare_cache_snapshot(self.payload)
        with self.assertRaises(reader.FirewallReadError) as error:
            reader.prepare_snapshot(publication, [(*row[:11], True) for row in publication.firewalls],
                                    [(row[1], *license, True) for row in publication.firewalls for license in row[11]],
                                    (publication.published_at, publication.digest), self.now)
        self.assertEqual(error.exception.code, 'observacao_futura')

    def test_legacy_naive_clock_uses_native_timezone_not_publication_time(self):
        item = self.snapshot[('REG_PRIVATE', 'SERIAL_PRIVATE')]
        self.assertEqual(item['ultima_verificacao'].isoformat(), '2026-12-08T16:59:00+00:00')
        self.assertNotEqual(item['ultima_verificacao'], self.publication.published_at)
        self.assertEqual(item['licencas'][0]['coletado_em'], item['ultima_verificacao'])

    def test_missing_expiry_stays_unknown_even_with_days_available(self):
        self.record['licencas'][0].update(expiracao=None, dias_restantes=365)
        self.prepare()
        license = self.snapshot[('REG_PRIVATE', 'SERIAL_PRIVATE')]['licencas'][0]
        self.assertIsNone(license['expiracao_em'])
        self.assertIsNone(license['expiracao_data'])
        self.assertEqual(license['dias_restantes_coletados'], 365)

    def test_previous_license_preserves_last_valid_clock_and_unknown_last_valid(self):
        self.record['licencas'][0].update(dados_anteriores=True, ultima_coleta_valida='2026-12-01T10:00:00-03:00',
                                         status='indisponivel', status_ultima_coleta_valida='registered')
        self.prepare()
        license = self.snapshot[('REG_PRIVATE', 'SERIAL_PRIVATE')]['licencas'][0]
        self.assertEqual(license['coletado_em'], license['ultima_coleta_valida'])
        self.assertEqual(license['coletado_em'].day, 1)
        self.record['licencas'][0].pop('ultima_coleta_valida')
        self.prepare()
        self.assertIsNone(self.snapshot[('REG_PRIVATE', 'SERIAL_PRIVATE')]['licencas'][0]['coletado_em'])

    def test_fetch_uses_one_read_only_repeatable_transaction_and_three_selects(self):
        self.cache.write_text(json.dumps(self.payload), encoding='utf-8-sig')
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = self.marker
        cursor.fetchall.side_effect = [self.rows, self.licenses]
        with patch.object(operational_postgres, 'connect_collector') as connect, \
                patch.object(operational_postgres, '_identity') as identity:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.snapshot)
        connect.assert_called_once_with(read_only=True)
        identity.assert_called_once_with(cursor)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn("SET LOCAL statement_timeout='3s'", statements)
        self.assertTrue(all(sql.startswith(('SELECT', 'SET')) for sql in statements))
        self.assertEqual(sum(sql.startswith('SELECT') for sql in statements), 3)

    def test_failed_refresh_clears_memory_and_publishes_safe_status_without_flag_changes(self):
        self.load()
        before = self.config.read_bytes()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader.lookup(self.record, regional='REG_PRIVATE'))
        self.assertEqual(reader._snapshot, {})
        self.assertEqual(self.config.read_bytes(), before)
        status = json.loads(self.status.read_text())
        self.assertEqual(status['modo'], 'indisponivel_fallback_local')
        self.assertEqual(status['diagnostico'], 'falha_na_leitura')
        self.assertNotIn('SECRET_PRIVATE', self.status.read_text())

    def test_disable_during_fetch_discards_result(self):
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})

    def test_expired_disabled_and_backward_monotonic_clock_never_serve_sql_evidence(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot') as fetch:
            for moment in (99, 111):
                with patch.object(reader, 'monotonic', return_value=moment):
                    self.assertIsNone(reader.lookup(self.record, regional='REG_PRIVATE'))
        fetch.assert_not_called()
        self.config.write_text('{"enabled":false}')
        self.assertIsNone(reader.lookup(self.record, regional='REG_PRIVATE'))

    def test_audit_default_has_no_sql_worker_or_ui_integration(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertFalse(result['leitura_postgresql_habilitada'])
        self.assertTrue(result['worker_instalado'])
        self.assertFalse(result['integracao_telas_ativada'])
        self.assertEqual(result['superficies_preparadas'], [
            'firewalls', 'detalhe_regional', 'regionais', 'notificacoes',
            'mapa', 'fluxo_neural', 'exportacao_fluxo_neural'])
        self.assertFalse(result['postgresql_acessado'])

    def test_explicit_database_check_never_enables_reader_refreshes_or_exports_secrets(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), patch.object(reader, 'refresh') as refresh, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        refresh.assert_not_called()
        self.assertFalse(self.config.exists())
        result = json.loads(output.getvalue())
        self.assertTrue(result['publicacao_sql_confere'])
        self.assertEqual((result['firewalls'], result['licencas']), (1, 1))
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertNotIn('192.0.2.1', output.getvalue())

    def test_error_diagnostics_do_not_export_paths_queries_or_credentials(self):
        with patch.object(Path, 'read_text', side_effect=OSError('SECRET_PRIVATE_PATH')):
            with self.assertRaises(reader.FirewallReadError) as error:
                reader.fetch_snapshot()
        self.assertNotIn('SECRET_PRIVATE', str(error.exception))
        for exception in (RuntimeError('SECRET_PRIVATE_SQL'), reader.FirewallReadError('conteudo_divergente')):
            with patch.object(reader, 'fetch_snapshot', side_effect=exception), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main(['--check-database']), 1)
            self.assertNotIn('SECRET_PRIVATE', output.getvalue())

    def test_example_stays_disabled_and_only_web_and_startup_reference_reader(self):
        root = Path(__file__).resolve().parents[2]
        for filename in ('web_config.py', 'run_web_service.py'):
            self.assertIn('firewall_reader', (root / filename).read_text(encoding='utf-8-sig'))
        self.assertNotIn('firewall_reader', (root / 'services/operational_postgres.py').read_text(encoding='utf-8-sig'))
        self.assertEqual(json.loads((root / 'scripts/database/operational-postgres-firewalls-read.example.json').read_text()),
                         {'enabled': False})


if __name__ == '__main__':
    unittest.main()
