"""AP reader is opt-in, scoped, memory-only for lookups and isolated from collectors."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from services import operational_postgres
from tests.unit import operational_ap_postgres_audit_test as audit_fixtures
from tests.unit.operational_ap_shadow_test import NOW


class ApReaderTest(unittest.TestCase):
    def setUp(self):
        audit_fixtures.OperationalApPostgresAuditTest.setUp(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / 'read.json'
        self.now = NOW + timedelta(seconds=1)
        self.record = deepcopy(self.native['aps'][0])
        self.controller = self.controllers[0][0]
        self.snapshot = self.prepare()
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.config), patch.object(reader, '_snapshot', {}),
            patch.object(reader, 'STATUS_PATH', self.config.parent / 'status.json'),
            patch.object(reader, '_worker', None),
            patch.object(reader, '_read_counts', {'postgresql': 0, 'cache_local': 0}),
            patch.object(reader, '_last_projection', None),
            patch.object(reader, '_surface_reads', {}),
            patch.object(reader, '_fallback_diagnostics', {}),
            patch.object(reader, '_loaded_at', None), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=self.now),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(
            changes.get('publication', self.publication), changes.get('controllers', self.controllers),
            changes.get('sites', self.sites), changes.get('aps', self.aps), changes.get('markers', self.markers),
            changes.get('now', self.now))

    def enable(self):
        self.config.write_text('{"enabled":true}', encoding='utf-8-sig')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertTrue(reader.refresh())

    def lookup(self, record=None, **scope):
        return reader.lookup(self.record if record is None else record, **{
            'controller': self.controller, 'site': 'SITE_PRIVATE', 'regional': 'REG_BAHIA', **scope})

    def test_default_lookup_performs_no_file_access_sql_or_refresh(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertIsNone(self.lookup())
        enabled.assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(list(self.config.parent.iterdir()), [])

    def test_flag_requires_explicit_boolean_and_authorized_production_runtime(self):
        for value in ('{}', '{"enabled":false}', '{"enabled":"true"}', '{"enabled":1}', 'invalid'):
            self.config.write_text(value)
            self.assertFalse(reader.enabled())
        self.enable()
        self.assertTrue(reader.enabled())
        for machine, mode in (('OTHER', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'prodution')):
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                self.assertFalse(reader.enabled())
                self.assertFalse(reader.refresh())
            fetch.assert_not_called()

    def test_direct_database_fetch_refuses_wrong_runtime_before_files_or_credentials(self):
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader, 'load_ap_publication') as load, \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.ApReadError) as error:
                reader.fetch_snapshot()
        self.assertEqual(error.exception.code, 'contexto_nao_autorizado')
        load.assert_not_called()
        connect.assert_not_called()

    def test_snapshot_contains_only_published_ap_and_native_scoped_fields(self):
        item = self.snapshot[(self.controller, self.record['mac'])]
        self.assertEqual(item['site_id'], 'SITE_PRIVATE')
        self.assertEqual(item['codigo_regional'], 'REG_BAHIA')
        self.assertEqual(item['coletado_em'], NOW)
        for key in ('password', 'vap_table', 'radios_nativos', 'psk'):
            self.assertNotIn(key, item)
        self.assertNotIn('SECRET_PRIVATE', repr(item))

    def test_retained_sql_aps_are_validated_but_not_adopted_even_with_explicit_clock(self):
        for stamp in (NOW, None):
            extra = list(self.aps[0])
            extra[1], extra[11] = '00:11:22:33:44:66', stamp
            result = self.prepare(aps=[*self.aps, extra])
            self.assertEqual(result, self.snapshot)

    def test_exact_count_and_matching_marker_do_not_hide_ap_field_changes(self):
        for position, replacement in ((2, 'OTHER_SITE'), (3, 'OTHER_NAME'), (4, '198.51.100.2'),
                                      (5, 'OTHER_CODE'), (6, 'OTHER_MODEL'), (7, 'OTHER_FIRMWARE'),
                                      (8, 'offline'), (9, 0), (10, 0), (12, True)):
            row = list(self.aps[0])
            row[position] = replacement
            with self.assertRaises(reader.ApReadError) as error:
                self.prepare(aps=[row])
            self.assertEqual(error.exception.code, 'conteudo_divergente')

    def test_wrong_site_regional_controller_missing_row_or_marker_reject_snapshot(self):
        site = list(self.sites[0])
        site[3] = 'REG_OTHER'
        for changes in ({'sites': [site]}, {'aps': []}, {'markers': []}, {'sites': []},
                        {'controllers': [(self.controller, '192.0.2.2', 8443)]},
                        {'markers': [(*self.markers[0][:3], '0' * 64)]}):
            with self.assertRaises(reader.ApReadError):
                self.prepare(**changes)

    def test_duplicates_naive_clocks_invalid_types_and_future_publication_are_rejected(self):
        for changes in ({'aps': self.aps * 2}, {'sites': self.sites * 2}, {'markers': self.markers * 2}):
            with self.assertRaises(reader.ApReadError) as error:
                self.prepare(**changes)
            self.assertEqual(error.exception.code, 'estrutura_invalida')
        for now, code in ((NOW.replace(tzinfo=None), 'data_invalida'),
                          (NOW - timedelta(seconds=1), 'publicacao_futura')):
            with self.assertRaises(reader.ApReadError) as error:
                self.prepare(now=now)
            self.assertEqual(error.exception.code, code)

    def test_lookup_requires_full_identity_and_never_matches_name_ip_or_different_site(self):
        self.load()
        self.assertIsNotNone(self.lookup())
        self.assertIsNotNone(self.lookup(dict(self.record, mac='001122334455')))
        for scope in ({'controller': 'OTHER'}, {'site': 'OTHER'}, {'regional': 'REG_OTHER'},
                      {'controller': None}, {'site': True}, {'regional': ' REG_BAHIA'}):
            self.assertIsNone(self.lookup(**scope))
        for changes in ({'mac': None}, {'mac': '00:11:22:33:44:66'}, {'site_id': 'OTHER'},
                        {'controladora_id': 'OTHER'}, {'regional': 'REG_OTHER'}, {'codigo_regional': 'REG_OTHER'}):
            self.assertIsNone(self.lookup(dict(self.record, **changes)))

    def test_lookup_is_detached_and_never_opens_sql_or_relabels_collection_clock(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = self.lookup()
            result['status'] = 'changed'
            self.assertEqual(self.lookup()['status'], 'online')
            self.assertEqual(self.lookup()['coletado_em'], NOW)
        fetch.assert_not_called()

    def test_expiry_disable_and_runtime_change_preserve_local_fallback(self):
        self.load()
        for clock in (99, 111):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertIsNone(self.lookup())
        self.config.write_text('{"enabled":false}')
        self.assertIsNone(self.lookup())
        self.enable()
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}):
            self.assertIsNone(self.lookup())

    def test_refresh_failure_clears_memory_and_logs_only_static_code(self):
        self.load()
        logger = MagicMock()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE 192.0.2.1')):
            self.assertFalse(reader.refresh(logger))
        self.assertIsNone(self.lookup())
        self.assertNotIn('SECRET', repr(logger.mock_calls))
        self.assertNotIn('192.0.2.1', repr(logger.mock_calls))

    def test_disabled_refresh_does_not_query_and_disabling_during_fetch_clears_memory(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
        fetch.assert_not_called()
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._loaded_at)

    def test_fetch_uses_four_read_only_selects_and_never_starts_integrations(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchall.side_effect = [self.controllers, self.sites, self.aps, self.markers]
        manager = MagicMock()
        manager.__enter__.return_value = connection
        with patch.object(reader, 'load_ap_publication', return_value=self.publication), \
                patch.object(operational_postgres, 'connect_collector', return_value=manager) as connect, \
                patch.object(operational_postgres, '_identity') as identity:
            self.assertEqual(reader.fetch_snapshot(), self.snapshot)
        connect.assert_called_once_with(read_only=True)
        identity.assert_called_once_with(cursor)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn("statement_timeout='3s'", statements[1])
        self.assertEqual(sum(sql.startswith('SELECT ') for sql in statements), 4)
        self.assertFalse(any(sql.startswith(('UPDATE', 'INSERT', 'DELETE', 'LOCK')) for sql in statements))

    def test_fetch_driver_failure_is_sanitized(self):
        with patch.object(reader, 'load_ap_publication', side_effect=RuntimeError('SECRET_PRIVATE')):
            with self.assertRaises(reader.ApReadError) as error:
                reader.fetch_snapshot()
        self.assertEqual(error.exception.code, 'falha_na_leitura')
        self.assertNotIn('SECRET', str(error.exception))

    def test_default_audit_does_not_query_start_worker_refresh_or_write(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch.object(reader, 'refresh') as refresh, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        refresh.assert_not_called()
        report = json.loads(output.getvalue())
        for key in ('leitura_postgresql_habilitada', 'integracao_telas_ativada',
                    'postgresql_acessado', 'arquivos_modificados'):
            self.assertFalse(report[key])
        self.assertTrue(report['worker_instalado'])
        self.assertEqual(report['superficies_preparadas'], ['antenas', 'detalhe_regional', 'regionais', 'notificacoes',
                                                         'mapa', 'fluxo_neural', 'exportacao_fluxo_neural'])
        self.assertEqual(list(self.config.parent.iterdir()), [])

    def test_explicit_database_audit_reports_only_aggregates_without_enabling_reader(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot) as fetch, \
                patch.object(reader, 'refresh') as refresh, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        fetch.assert_called_once_with()
        refresh.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['publicacao_sql_confere'])
        self.assertEqual(result['aps_confirmados_e_validados'], 1)
        self.assertEqual(result['sites_com_aps_validados'], 1)
        self.assertEqual(result['por_status'], {'online': 1})
        self.assertFalse(result['leitura_postgresql_habilitada'])
        self.assertFalse(self.config.exists())
        for sensitive in ('PRIVATE', self.record['ip'], self.record['mac']):
            self.assertNotIn(sensitive, output.getvalue())

    def test_example_is_disabled_and_startup_and_ui_hooks_are_optional(self):
        self.assertEqual(json.loads((reader.ROOT / 'scripts/database/operational-postgres-aps-read.example.json').read_text()),
                         {'enabled': False})
        for filename in ('web_config.py', 'run_web_service.py'):
            self.assertIn('ap_reader', (reader.ROOT / filename).read_text(encoding='utf-8-sig'))

    def test_unbound_site_is_never_assigned_by_ap_name_or_ip(self):
        from services.operational_ap_postgres import prepare_ap_snapshot, _row_digest

        publication = prepare_ap_snapshot(self.native, {'regionais': {'REG_OTHER': {}}}, NOW)
        rows = list(publication.catalog.aps)
        snapshot = self.prepare(publication=publication, sites=list(publication.sites), aps=rows,
                                markers=[(*row[:2], row[11], _row_digest(publication, row)) for row in rows])
        self.assertIsNone(next(iter(snapshot.values()))['codigo_regional'])
        self.snapshot = snapshot
        self.load()
        self.assertIsNone(self.lookup())
        self.assertIsNone(self.lookup(regional='REG_OTHER'))

    def test_audit_failure_is_sanitized_and_does_not_enable_reading(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE 192.0.2.1')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
        result = json.loads(output.getvalue())
        self.assertFalse(result['publicacao_sql_confere'])
        self.assertEqual(result['diagnostico'], 'falha_na_leitura')
        self.assertFalse(self.config.exists())
        self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
