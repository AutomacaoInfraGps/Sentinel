"""Link reader remains opt-in, current-identity-only and isolated from web/collectors."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_link_reader as audit
from services import link_reader as reader
from services import operational_postgres
from services import regional_structure_storage as regional_storage
from services.operational_link_postgres import prepare_link_snapshot, _row_digest
from tests.unit.operational_link_postgres_audit_test import record, payload, NOW


class LinkReaderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / 'read.json'
        self.status = Path(temporary.name) / 'status.json'
        self.now = NOW
        self.record = record()
        self.current = payload([self.record])
        self.publication = prepare_link_snapshot(self.current, self.now)
        self.rows = [(*row, True) for row in self.publication.rows]
        self.markers = [(*row[:2], row[22], _row_digest(row)) for row in self.publication.rows]
        self.snapshot = reader.prepare_snapshot(self.publication, self.rows, self.markers, self.current, self.now)
        for context in (
            patch.object(regional_storage, 'CONFIG_PATH', self.config.parent / 'regional-storage.json'),
            patch.object(regional_storage, 'REQUIRED_PATH', self.config.parent / 'regional-sql-only.json'),
            patch.object(reader, 'CONFIG_PATH', self.config), patch.object(reader, '_snapshot', {}),
            patch.object(reader, 'STATUS_PATH', self.status), patch.object(reader, '_read_counts', {'postgresql': 0, 'cache_local': 0}),
            patch.object(reader, '_last_projection', None), patch.object(reader, '_worker', None),
            patch.object(reader, '_surface_reads', {}),
            patch.object(reader, '_loaded_at', None), patch.object(reader, '_now', return_value=self.now),
            patch.object(reader, 'monotonic', return_value=100.0),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def enable(self):
        self.config.write_text('{"enabled":true}', encoding='utf-8-sig')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertTrue(reader.refresh())

    def test_default_and_empty_requests_do_not_read_config_sql_or_start_workers(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(reader.threading, 'Thread') as thread:
            self.assertIsNone(reader.lookup(self.record, regional='REG_A'))
            self.assertEqual(reader.project(self.record, regional='REG_A'), self.record)
            self.assertEqual(reader.project_records([]), [])
        enabled.assert_not_called()
        fetch.assert_not_called()
        thread.assert_not_called()
        self.assertEqual(list(self.config.parent.iterdir()), [])

    def test_flag_is_explicit_boolean_and_runtime_refuses_hml_other_computer_and_typos(self):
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

    def test_fetch_refuses_wrong_runtime_before_source_credentials_and_driver(self):
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader, 'load_link_publication') as load, \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.LinkReadError) as error:
                reader.fetch_snapshot()
        self.assertEqual(error.exception.code, 'contexto_nao_autorizado')
        load.assert_not_called()
        connect.assert_not_called()

    def test_current_confirmed_identity_only_not_retained_or_unconfirmed_or_bootstrap(self):
        old = record('RETAINED', coletado_em='2026-11-18T12:00:00Z')
        excluded = record('UNCONFIRMED')
        publication = prepare_link_snapshot(payload([self.record, old, excluded]), self.now)
        rows = [(*row, True) for row in publication.rows]
        bootstrap = list(rows[0])
        bootstrap[1], bootstrap[22], bootstrap[24] = 'BOOTSTRAP', None, None
        rows.append(tuple(bootstrap))
        markers = [(*row[:2], row[22], _row_digest(row)) for row in publication.rows]
        current = payload([self.record, dict(excluded, status='offline', coleta_status_confirmada=False,
                                              modo_verificacao='fortimanager_device_offline', coletado_em=None)])
        snapshot = reader.prepare_snapshot(publication, rows, markers, current, self.now)
        self.assertEqual(list(snapshot), [('REG_A', 'LINK_PRIVATE')])

    def test_zero_current_confirmations_does_not_adopt_old_sql_observations(self):
        current = payload([dict(self.record, coleta_status_confirmada=False)])
        self.assertEqual(reader.prepare_snapshot(self.publication, self.rows, self.markers, current, self.now), {})

    def test_exact_source_fields_and_markers_are_required_not_counts_alone(self):
        for index, value in ((3, 'wan-other'), (4, '192.0.2.99'), (9, '198.51.100.99'),
                             (12, 'offline'), (20, 100), (24, 'proxy_interface')):
            changed = list(self.rows[0])
            changed[index] = value
            with self.subTest(index=index), self.assertRaises(reader.LinkReadError) as error:
                reader.prepare_snapshot(self.publication, [tuple(changed)], self.markers, self.current, self.now)
            self.assertEqual(error.exception.code, 'publicacao_divergente')
        for rows, markers in (([], self.markers), (self.rows, []),
                              ([(*self.publication.rows[0], False)], self.markers)):
            with self.assertRaises(reader.LinkReadError):
                reader.prepare_snapshot(self.publication, rows, markers, self.current, self.now)

    def test_newer_current_catalog_or_changed_metadata_blocks_instead_of_freshening(self):
        for changes in ({'coletado_em': '2026-12-08T13:01:00Z'}, {'provedor': 'changed-provider'},
                        {'interface_monitorada': 'changed-interface'}):
            with self.subTest(changes=changes), self.assertRaises(reader.LinkReadError) as error:
                reader.prepare_snapshot(self.publication, self.rows, self.markers,
                                        payload([record(**changes)]), self.now)
            self.assertEqual(error.exception.code, 'catalogo_atual_divergente')

    def test_duplicate_ids_naive_dates_and_invalid_presence_fail_closed(self):
        changed = list(self.rows[0])
        changed[22] = changed[22].replace(tzinfo=None)
        for rows in (self.rows * 2, [tuple(changed)], [(*self.publication.rows[0], 1)]):
            with self.assertRaises(reader.LinkReadError) as error:
                reader.prepare_snapshot(self.publication, rows, self.markers, self.current, self.now)
            self.assertEqual(error.exception.code, 'estrutura_invalida')

    def test_future_publication_observation_and_invalid_validation_clock_are_rejected(self):
        for now, reason in ((self.now.replace(tzinfo=None), 'data_invalida'),
                            (self.now - timedelta(seconds=1), 'publicacao_futura')):
            with self.assertRaises(reader.LinkReadError) as error:
                reader.prepare_snapshot(self.publication, self.rows, self.markers, self.current, now)
            self.assertEqual(error.exception.code, reason)
        current = payload([record(coletado_em='2026-12-08T15:00:00Z')])
        future = prepare_link_snapshot(current, self.now)
        with self.assertRaises(reader.LinkReadError) as error:
            reader.prepare_snapshot(future, [(*row, True) for row in future.rows],
                                    [(*row[:2], row[22], _row_digest(row)) for row in future.rows], current, self.now)
        self.assertEqual(error.exception.code, 'observacao_invalida')

    def test_fetch_uses_read_only_consistent_transaction_with_bounded_queries(self):
        path = self.config.parent / 'catalog.json'
        path.write_text(json.dumps(self.current))
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.side_effect = [self.rows, self.markers]
        with patch.object(reader, 'CATALOG_PATH', path), \
                patch.object(reader, 'load_link_publication', return_value=self.publication), \
                patch.object(operational_postgres, 'connect_collector') as connect, \
                patch.object(operational_postgres, '_identity') as identity:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.snapshot)
        connect.assert_called_once_with(read_only=True)
        identity.assert_called_once_with(cursor)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn("SET LOCAL statement_timeout='3s'", statements)
        self.assertEqual(sum(sql.startswith('SELECT') for sql in statements), 2)
        self.assertTrue(all(sql.startswith(('SELECT', 'SET')) for sql in statements))

    def test_sql_failure_clears_memory_and_publishes_only_safe_status_without_changing_flag(self):
        self.load()
        before = self.config.read_bytes()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})
        self.assertIsNone(reader._loaded_at)
        self.assertEqual(self.config.read_bytes(), before)
        status = json.loads(self.status.read_text())
        self.assertEqual(status['modo'], 'indisponivel_fallback_local')
        self.assertEqual(status['diagnostico'], 'falha_na_leitura')
        self.assertNotIn('PRIVATE', self.status.read_text())

    def test_disable_during_fetch_discards_result(self):
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})

    def test_batch_does_one_memory_check_and_never_opens_sql(self):
        self.load()
        records = [deepcopy(self.record) for _ in range(88)]
        with patch.object(reader, 'enabled', return_value=True) as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(reader.project_records(records, regional='REG_A'), records)
        enabled.assert_called_once_with()
        fetch.assert_not_called()

    def test_lookup_is_exact_scoped_returns_copy_and_never_guesses_from_ip_or_name(self):
        self.load()
        for changes, regional in (({'id': None}, 'REG_A'), ({'id': True}, 'REG_A'),
                                  ({'id': 'OTHER'}, 'REG_A'), ({'regional': 'REG_B'}, 'REG_A'),
                                  ({}, 'REG_B'), ({}, None)):
            self.assertIsNone(reader.lookup(dict(self.record, **changes), regional=regional))
        item = reader.lookup(self.record, regional='REG_A')
        item['status'] = 'changed'
        self.assertNotEqual(reader.lookup(self.record, regional='REG_A')['status'], 'changed')

    def test_expired_or_disabled_memory_never_changes_local_evidence(self):
        self.load()
        with patch.object(reader, 'monotonic', return_value=111):
            self.assertEqual(reader.project(self.record, regional='REG_A'), self.record)
            self.assertIsNone(reader.lookup(self.record, regional='REG_A'))
        self.config.write_text('{"enabled":false}')
        self.assertIsNone(reader.lookup(self.record, regional='REG_A'))

    def test_same_observation_preserves_all_fields_and_legacy_timestamp_format(self):
        self.load()
        original = dict(self.record, sla_data={'monitor': 'original'}, provedor='manual-provider',
                        tipo='physical', papel_link='principal', interface_local='lan',
                        packet_loss_percent=0, credential_ref='PRIVATE')
        result = reader.project(original, regional='REG_A')
        self.assertEqual(result, original)
        self.assertIsNot(result, original)

    def test_newer_sql_changes_only_scalar_evidence_and_preserves_local_metadata(self):
        self.load()
        original = dict(self.record, status='offline', packet_loss_percent=100,
                        coletado_em='2026-12-08T09:00:00-03:00', ultima_verificacao='2026-12-08T09:00:00',
                        provedor='manual-provider', velocidade='1 Gbps', interface_local='lan', papel_link='redundancia')
        before = deepcopy(original)
        result = reader.project(original, regional='REG_A')
        self.assertEqual(original, before)
        self.assertEqual(result['status'], 'online')
        self.assertEqual(result['packet_loss_percent'], 0)
        self.assertEqual(result['coletado_em'], '2026-12-08T10:00:00-03:00')
        self.assertEqual(result['ultima_verificacao'], '2026-12-08T10:00:00')
        for field in ('provedor', 'velocidade', 'interface_local', 'papel_link'):
            self.assertEqual(result[field], original[field])

    def test_newer_local_same_time_conflict_protection_and_unconfirmed_data_stay_local(self):
        self.load()
        for changes in ({'coletado_em': '2026-12-08T13:30:00Z', 'status': 'offline'},
                        {'status': 'offline'}, {'coleta_status_confirmada': False},
                        {'modo_verificacao': 'fortimanager_device_offline', 'coleta_status_confirmada': False},
                        {'coletado_em': None}, {'coletado_em': '2026-12-08T10:00:00'},
                        {'ativo': False}, {'em_manutencao': True}, {'ativo': 'true'}, {'status': 'maintenance'}):
            original = dict(self.record, **changes)
            with self.subTest(changes=changes):
                self.assertEqual(reader.project(original, regional='REG_A'), original)

    def test_changed_endpoint_interface_address_origin_and_sdwan_member_never_rebind(self):
        self.load()
        for changes in ({'fortigate_host': '192.0.2.99'}, {'fortigate_porta': 8443},
                        {'interface_monitorada': 'wan-other'}, {'ip': '198.51.100.99'},
                        {'origem_sync': 'fallback_local'}, {'firewall_serial': 'OTHER'},
                        {'vdom': 'OTHER'}, {'sdwan_member_id': '2'}, {'priority': 2}):
            original = dict(self.record, coletado_em='2026-12-08T12:00:00Z', **changes)
            with self.subTest(changes=changes):
                self.assertEqual(reader.project(original, regional='REG_A'), original)

    def test_raw_sla_diagnostics_are_not_assigned_a_new_sql_timestamp(self):
        self.load()
        for field in ('sla_data', 'status_reason', 'status_details', 'warning_resumo', 'erro'):
            original = dict(self.record, coletado_em='2026-12-08T12:00:00Z', **{field: {'original': True}})
            self.assertEqual(reader.project(original, regional='REG_A'), original)

    def test_newer_local_verification_attempt_is_not_overwritten_by_older_sql_evidence(self):
        self.load()
        for verified in ('2026-12-08T10:30:00', '2026-12-08T13:30:00+00:00'):
            original = dict(self.record, coletado_em='2026-12-08T12:00:00Z', ultima_verificacao=verified)
            self.assertEqual(reader.project(original, regional='REG_A'), original)

    def test_reused_link_id_and_address_across_regionals_are_kept_separate(self):
        current = payload([self.record])
        current['regionais']['REG_B'] = {'links_internet_auto': [dict(self.record)]}
        publication = prepare_link_snapshot(current, self.now)
        snapshot = reader.prepare_snapshot(
            publication, [(*row, True) for row in publication.rows],
            [(*row[:2], row[22], _row_digest(row)) for row in publication.rows], current, self.now)
        self.assertEqual(set(snapshot), {('REG_A', 'LINK_PRIVATE'), ('REG_B', 'LINK_PRIVATE')})

    def test_fetch_failure_does_not_expose_paths_queries_or_credentials(self):
        with patch.object(reader, 'load_link_publication', side_effect=OSError('SECRET_PRIVATE_PATH')), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.LinkReadError) as error:
                reader.fetch_snapshot()
        connect.assert_not_called()
        self.assertEqual(error.exception.code, 'falha_na_leitura')
        self.assertNotIn('SECRET_PRIVATE', str(error.exception))

    def test_proxy_mode_does_not_reuse_old_packet_loss_metric(self):
        current = payload([record(modo_verificacao='link_mode', coleta_status_origem='proxy_interface',
                                  link_mode_status='online', packet_loss_percent=100)])
        publication = prepare_link_snapshot(current, self.now)
        self.snapshot = reader.prepare_snapshot(publication, [(*row, True) for row in publication.rows],
                                                [(*row[:2], row[22], _row_digest(row)) for row in publication.rows],
                                                current, self.now)
        self.load()
        original = dict(self.record, coletado_em='2026-12-08T12:00:00Z', packet_loss_percent=100)
        result = reader.project(original, regional='REG_A')
        self.assertEqual(result['modo_verificacao'], 'link_mode')
        self.assertIsNone(result['packet_loss_percent'])

    def test_pilot_is_referenced_by_web_and_startup_but_example_remains_disabled(self):
        root = Path(__file__).resolve().parents[2]
        for name in ('web_config.py', 'run_web_service.py'):
            self.assertIn('link_reader', (root / name).read_text(encoding='utf-8-sig'))
        example = root / 'scripts/database/operational-postgres-links-read.example.json'
        self.assertEqual(json.loads(example.read_text()), {'enabled': False})

    def test_audit_default_is_read_only_no_sql_and_reports_no_worker_or_ui_integration(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertFalse(result['leitura_postgresql_habilitada'])
        self.assertTrue(result['worker_instalado'])
        self.assertFalse(result['integracao_telas_ativada'])
        self.assertEqual(result['superficies_preparadas'], [
            'links', 'detalhe_regional', 'regionais', 'notificacoes',
            'mapa', 'fluxo_neural', 'exportacao_fluxo_neural'])
        self.assertFalse(result['postgresql_acessado'])

    def test_audit_explicit_sql_check_does_not_enable_flag_refresh_or_export_sensitive_fields(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), patch.object(reader, 'refresh') as refresh, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        refresh.assert_not_called()
        self.assertFalse(self.config.exists())
        result = json.loads(output.getvalue())
        self.assertTrue(result['publicacao_sql_confere'])
        self.assertEqual(result['links_atuais_confirmados_e_validados'], 1)
        self.assertFalse(result['leitura_postgresql_habilitada'])
        for value in ('PRIVATE', '192.0.2.1', '198.51.100.1'):
            self.assertNotIn(value, output.getvalue())

    def test_audit_sql_failure_is_sanitized_and_never_activates_reader(self):
        for error in (RuntimeError('SECRET_PRIVATE'), reader.LinkReadError('publicacao_divergente')):
            with patch.object(reader, 'fetch_snapshot', side_effect=error), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main(['--check-database']), 1)
            self.assertNotIn('SECRET_PRIVATE', output.getvalue())
            self.assertFalse(json.loads(output.getvalue())['publicacao_sql_confere'])


if __name__ == '__main__':
    unittest.main()
