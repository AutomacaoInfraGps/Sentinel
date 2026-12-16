"""Configured WLAN reader is disabled by default, strict, scoped and memory-only."""

from copy import deepcopy
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_wlan_reader as audit
from services import wlan_reader as reader
from services import operational_postgres
from services.operational_wlan_postgres import prepare_wlan_snapshot, _row_digest
from tests.unit import operational_wlan_shadow_test as fixtures
from tests.unit import operational_wlan_postgres_audit_test as audit_fixtures


class WlanReaderTest(unittest.TestCase):
    def setUp(self):
        audit_fixtures.OperationalWlanPostgresAuditTest.setUp(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / 'read.json'
        self.native = fixtures.payload()
        self.now = fixtures.NOW + timedelta(seconds=5)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.config),
            patch.object(reader, 'STATUS_PATH', self.config.parent / 'status.json'),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, '_worker', None),
            patch.object(reader, '_started_at', fixtures.NOW.isoformat()),
            patch.object(reader, '_now', return_value=self.now), patch.object(reader, 'monotonic', return_value=100),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(changes.get('publication', self.publication),
                                       changes.get('controllers', self.controllers), changes.get('sites', self.sites),
                                       changes.get('rows', self.rows), changes.get('markers', self.markers), self.now)

    def enable(self):
        self.config.write_text('{"enabled":true}', encoding='utf-8-sig')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def project(self, source=None, **kwargs):
        source = self.native if source is None else source
        return reader.project_sites(source['sites'], controller=source['controller'],
                                    regional=kwargs.pop('regional', 'REG_BAHIA'),
                                    audit_surface=kwargs.pop('audit_surface', 'antenas'), **kwargs)

    def observed(self, surface='antenas'):
        return reader.read_audit_snapshot()['por_superficie'][surface]

    def test_catalog_copies_one_snapshot_for_51_regions_without_changing_concordance(self):
        self.load()
        source = deepcopy(self.native)
        first = deepcopy(source['sites'][0])
        source['sites'] = [first] + [dict(deepcopy(first), nome='REG_%s' % index) for index in range(1, 51)]
        bindings = {site['nome']: ('REG_BAHIA' if index == 0 else site['nome'])
                    for index, site in enumerate(source['sites'])}
        regions = {code: {} for code in bindings.values()}
        for site in source['sites']:
            reader.project_sites([site], controller=source['controller'], regional=bindings[site['nome']], audit_surface='mapa')
        expected = deepcopy(self.observed('mapa')['fontes'])
        self.assertGreater(expected['postgresql'], 0)
        reader._surfaces.clear()
        before = deepcopy(source)
        with patch.object(reader, '_batch_snapshot', wraps=reader._batch_snapshot) as snapshot, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            reader.validate_catalog(source, regions, lambda regions, name: bindings[name], audit_surface='mapa')
        snapshot.assert_called_once_with()
        fetch.assert_not_called()
        self.assertEqual(self.observed('mapa')['fontes'], expected)
        self.assertEqual(source, before)

    def test_empty_or_unauthorized_catalog_never_loads_snapshot(self):
        self.enable()
        with patch.object(reader, '_batch_snapshot') as snapshot:
            reader.validate_catalog(self.native, {'OTHER': {}}, lambda *args: None, audit_surface='mapa')
        snapshot.assert_not_called()

    def test_flag_requires_boolean_and_rigel_production_never_hml(self):
        self.assertFalse(reader.enabled())
        for value in ('true', '1', 'null', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            self.config.write_text(value)
            self.assertFalse(reader.enabled())
        self.enable()
        self.assertTrue(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'typo')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}):
                self.assertFalse(reader.enabled())

    def test_unloaded_request_does_not_read_config_sql_refresh_or_touch_files(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.project(), self.native['sites'])
        enabled.assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(list(self.config.parent.iterdir()), [])
        self.assertEqual(self.observed()['fallbacks_por_motivo'], {'snapshot_indisponivel': 1})

    def test_exact_match_validates_only_configuration_without_mutating_merged_runtime_or_secrets(self):
        self.load()
        source = deepcopy(self.native)
        source['sites'][0]['redes_wifi'] = [{'nome': 'RUNTIME_ONLY', 'transmissao': ['PRIVATE_AP']}]
        before = deepcopy(source)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = self.project(source)
        fetch.assert_not_called()
        self.assertEqual(result, before['sites'])
        self.assertEqual(source, before)
        result[0]['redes_wifi'][0]['nome'] = 'changed copy'
        self.assertEqual(source, before)
        self.assertEqual(self.observed()['fontes'], {'postgresql': 1, 'cache_local': 0})
        self.assertNotIn('PRIVATE', json.dumps(reader.read_audit_snapshot()))

    def test_disabled_and_expired_or_negative_ttl_preserve_source_and_fallback(self):
        for mode in ('disabled', 'expired', 'negative'):
            self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'monotonic', return_value=111 if mode == 'expired' else 99 if mode == 'negative' else 100):
                self.assertEqual(self.project(), self.native['sites'])
        self.assertEqual(self.observed()['fontes']['postgresql'], 0)

    def test_identity_binding_controller_and_confirmation_fail_closed_without_name_guessing(self):
        self.load()
        changes = ({'id': 'OTHER'}, {'nome': 'OTHER'}, {'regional': 'REG_OTHER'},
                   {'codigo_regional': 'REG_OTHER'}, {'controladora_id': 'OTHER'},
                   {'coleta_wlans_confirmada': False})
        for change in changes:
            source = deepcopy(self.native)
            source['sites'][0].update(change)
            self.assertEqual(self.project(source), source['sites'])
        source = deepcopy(self.native)
        source['controller']['ip'] = '192.0.2.99'
        self.project(source)
        self.project(regional='REG_OTHER')
        self.assertEqual(self.observed()['fontes'], {'postgresql': 0, 'cache_local': 8})

    def test_same_ssid_or_network_id_cannot_replace_native_wlan_id(self):
        self.load()
        source = deepcopy(self.native)
        source['sites'][0]['wlans_configuradas'][0]['wlan_id'] = 'other'
        self.project(source)
        self.assertEqual(self.observed()['fallbacks_por_motivo'], {'conteudo_divergente': 1})

    def test_inactive_configuration_is_valid_not_a_runtime_offline_or_maintenance_claim(self):
        self.native['sites'][0]['wlans_configuradas'][0]['ativo'] = False
        self.publication = prepare_wlan_snapshot(self.native, fixtures.REGIONS, self.now)
        self.rows = list(self.publication.catalog.rows)
        self.markers = [(*row[:3], row[7], _row_digest(self.publication, row)) for row in self.rows]
        self.load()
        self.assertEqual(self.project(), self.native['sites'])
        self.assertEqual(self.observed()['fontes']['postgresql'], 1)
        self.assertTrue(reader.read_audit_snapshot()['transmissao_e_lista_mesclada_nao_validadas'])

    def test_different_clocks_receipts_origin_and_fields_stay_local(self):
        self.load()
        for field, value in (('nome', 'OTHER'), ('networkconf_id', 'net2'), ('bandas', ['6g']),
                             ('origem', 'runtime_ap'), ('ativo', 'true')):
            source = deepcopy(self.native)
            source['sites'][0]['wlans_configuradas'][0][field] = value
            self.assertEqual(self.project(source), source['sites'])
        source = fixtures.payload(fixtures.NOW - timedelta(seconds=1))
        self.project(source)
        self.assertEqual(self.observed()['fontes']['postgresql'], 0)
        self.assertIn('coleta_divergente', self.observed()['fallbacks_por_motivo'])

    def test_unknown_surface_rejected_and_empty_list_never_reads_memory(self):
        with self.assertRaises(ValueError):
            self.project(audit_surface='PRIVATE')
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(reader.project_sites([], controller={}, regional='', audit_surface='mapa'), [])
        snapshot.assert_not_called()

    def test_snapshot_requires_full_rows_markers_bindings_and_nonfuture_publication(self):
        for changes in ({'markers': []}, {'sites': []}, {'rows': []}, {'controllers': []}):
            with self.assertRaises(reader.WlanReadError):
                self.prepare(**changes)
        future = prepare_wlan_snapshot(fixtures.payload(), fixtures.REGIONS, self.now + timedelta(seconds=1))
        with self.assertRaises(reader.WlanReadError):
            self.prepare(publication=future)
        extra = list(self.rows[0])
        extra[2] = 'preserved'
        self.assertEqual(len(self.prepare(rows=[*self.rows, extra])['wlans']), 1)

    def test_unbound_site_is_preserved_without_association_even_with_matching_ssid(self):
        self.publication = prepare_wlan_snapshot(self.native, {'regionais': {'REG_OTHER': {}}}, self.now)
        self.sites = [(self.controllers[0][0], *site[:4], fixtures.NOW) for site in self.publication.catalog.sites]
        self.markers = [(*row[:3], row[7], _row_digest(self.publication, row)) for row in self.rows]
        self.load()
        self.assertEqual(self.project(), self.native['sites'])
        self.assertEqual(self.observed()['fontes']['postgresql'], 0)
        self.assertEqual(self.observed()['fallbacks_por_motivo'], {'vinculo_divergente': 1})

    def test_disabling_during_fetch_discards_snapshot_before_status_or_projection(self):
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_reader_and_audit_errors_are_sanitized_and_do_not_activate_configuration(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertFalse(self.config.exists())
        self.assertIsNone(reader._worker)

    def test_fetch_uses_four_bulk_readonly_queries_and_does_not_enable_reader(self):
        connection, cursor = fixtures.connection([])
        cursor.fetchall.side_effect = [self.controllers, self.sites, self.rows, self.markers]
        with patch.object(reader, 'load_wlan_publication', return_value=self.publication), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(len(reader.fetch_snapshot()['wlans']), 1)
        connect.assert_called_once_with(read_only=True)
        sql = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(sum('FROM operacional.' in value for value in sql), 4)
        self.assertFalse(any(value.startswith(('INSERT', 'UPDATE', 'DELETE', 'LOCK')) for value in sql))
        self.assertIsNone(reader._snapshot)
        self.assertFalse(self.config.exists())

    def test_unauthorized_fetch_blocks_files_and_connection_and_sanitizes_errors(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'DEV'}), \
                patch.object(reader, 'load_wlan_publication') as load, \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.WlanReadError):
                reader.fetch_snapshot()
        load.assert_not_called()
        connect.assert_not_called()
        with patch.object(reader, 'load_wlan_publication', side_effect=OSError('SECRET_PRIVATE')):
            with self.assertRaises(reader.WlanReadError) as error:
                reader.fetch_snapshot()
        self.assertNotIn('PRIVATE', str(error.exception))

    def test_disable_failure_and_atomic_status_failure_clear_memory_without_raw_exception_exports(self):
        self.load()
        logger = MagicMock()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh(logger))
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', reader.STATUS_PATH.read_text())
        self.assertNotIn('PRIVATE', repr(logger.mock_calls))
        self.load()
        with patch.object(reader.os, 'replace', side_effect=OSError('SECRET_PRIVATE')):
            with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
                self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertFalse(list(self.config.parent.glob('*.tmp')))
        self.load()
        self.config.write_text('{"enabled":false}')
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
        fetch.assert_not_called()

    def test_audit_default_is_readonly_sanitizes_status_and_explicit_sql_does_not_start_worker(self):
        self.load()
        for surface in reader.READ_SURFACES:
            self.project(audit_surface=surface)
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, patch.object(reader, 'start_reader') as start, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        start.assert_not_called()
        self.assertNotIn('PRIVATE', output.getvalue())
        report = json.loads(output.getvalue())
        self.assertFalse(report['postgresql_acessado'])
        self.assertTrue(report['leitor_preparado'])
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        self.assertEqual(json.loads(output.getvalue())['wlans_confirmadas_e_validadas'], 1)

    def test_audit_rejects_unknown_surface_reason_boolean_counts_and_stale_status(self):
        self.load()
        self.project()
        reader._publish_status('leitura_preparada', 1)
        original = json.loads(reader.STATUS_PATH.read_text())
        for kind in ('surface', 'reason', 'count', 'stale'):
            value = deepcopy(original)
            if kind == 'surface':
                value['leituras_observadas']['por_superficie']['PRIVATE'] = {}
            elif kind == 'reason':
                value['leituras_observadas']['por_superficie']['antenas']['fallbacks_por_motivo']['PRIVATE'] = 1
            elif kind == 'count':
                value['leituras_observadas']['por_superficie']['antenas']['fontes']['postgresql'] = True
            else:
                value['consultado_em_utc'] = (self.now - timedelta(seconds=11)).isoformat()
            reader.STATUS_PATH.write_text(json.dumps(value))
            with patch.object(audit, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = self.now
                with self.assertRaises(ValueError):
                    audit._observed_status()

    def test_worker_is_authorized_singleton_and_optional(self):
        with patch.object(reader.threading, 'Thread') as thread:
            worker = thread.return_value
            worker.is_alive.return_value = True
            self.assertIs(reader.start_reader(), worker)
            self.assertIs(reader.start_reader(), worker)
            thread.assert_called_once()
            self.assertTrue(thread.call_args.kwargs['daemon'])
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}):
            self.assertIsNone(reader.start_reader())


if __name__ == '__main__':
    unittest.main()
