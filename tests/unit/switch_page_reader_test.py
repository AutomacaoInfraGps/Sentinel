"""Actual switch view/startup AST tests without importing the application or collectors."""

import ast
from copy import deepcopy
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import types
import unittest
from unittest.mock import MagicMock, patch

from services import switch_reader as reader
from scripts.database import audit_switch_reader as audit
from tests.unit import switch_reader_test as reader_tests
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class SwitchPageReaderTest(unittest.TestCase):
    setUp = reader_tests.SwitchReaderTest.setUp
    enable = reader_tests.SwitchReaderTest.enable
    load = reader_tests.SwitchReaderTest.load

    def view(self, cached=None, *, manager_records=None, operational=None, api_records=None):
        cached = deepcopy(cached if cached is not None else {'Switch A': self.record})
        original = deepcopy(cached)
        manager = MagicMock()
        manager.switches = deepcopy(manager_records or [])
        manager._carregar_metadados.return_value = {'synthetic': True}

        def metadata(item, values):
            self.assertEqual(values, {'synthetic': True})
            item.update(modelo='manual-model', local='manual-location', is_core=False)
        manager._aplicar_metadados.side_effect = metadata

        def collect():
            manager.switches = deepcopy(api_records or [])
            return True
        manager._carregar_switches_api.side_effect = collect
        regionals = MagicMock()
        regionals.listar_regionais.return_value = ['REG_TLSV_POA', 'REG_DENIED']
        regionals.obter_regional.return_value = {}

        def group(records, regions):
            self.assertTrue(all(record['modelo'] == 'manual-model' for record in records))
            self.assertEqual(manager._resolver_cores_regionais.call_count, 1)
            return {
                code: [record for record in records if
                       ('REG_TLSV_POA' if record.get('regional') == 'TLSV POA' else 'REG_DENIED') == code]
                for code in regions
            }
        filtering = MagicMock(side_effect=lambda grouped: {'REG_TLSV_POA': grouped['REG_TLSV_POA']})
        namespace = {'switch_reader': reader}
        project = load_function('_projetar_switches_para_exibicao', namespace)
        projector = MagicMock(side_effect=project)
        scheduler = MagicMock()
        scheduler.list_firmware_inventory.return_value = [{
            'host': self.record['ip'], 'current_version': 'firmware-local',
            'model': 'detected-model', 'checked_at_brasilia': '2026-12-07T15:00:00',
        }]
        flash = MagicMock()
        function = load_function('listar_switches', {
            'gerenciador_regionais': regionals, 'gerenciador_switches': manager,
            '_display_regional_catalog': lambda: {
                code: regionals.obter_regional(code) for code in regionals.listar_regionais()},
            '_mapa_ler_json_output': lambda name: cached,
            '_fresh_operational_records': lambda group: deepcopy(operational or []),
            '_agrupar_switches_por_regionais_configuradas': group,
            '_filter_regional_dict_for_current_user': filtering,
            '_projetar_switches_para_exibicao': projector,
            'switch_update_scheduler': scheduler,
            '_switch_firmware_inventory_leitura_sql': lambda records, **kwargs: deepcopy(records),
            '_normalizar_host_switch': lambda value: str(value or '').strip().lower(),
            '_preferred_switch_model': lambda current, detected, source: current,
            'datetime': datetime, 'flash': flash,
            'render_template': lambda template, **values: values,
        })
        with patch('builtins.print'):
            result = function()
        flash.assert_not_called()
        self.assertEqual(cached, original)
        return result, manager, projector, filtering

    def test_actual_page_projects_only_scoped_rows_and_keeps_metadata_firmware_and_counters(self):
        self.load()
        cached = {'Switch A': self.record, 'PRIVATE_DENIED_HOST': dict(self.record, hostid='999', regional='DENIED')}
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result, manager, projector, filtering = self.view(cached)
        fetch.assert_not_called()
        manager._carregar_switches_api.assert_not_called()
        filtering.assert_called_once()
        projector.assert_called_once()
        self.assertEqual(list(projector.call_args.args[0]), ['REG_TLSV_POA'])
        region = result['regionais'][0]
        self.assertEqual(region['total_switches'], 1)
        self.assertEqual(region['warning'], 1)
        self.assertEqual(region['offline'], 0)
        item = region['switches'][0]
        self.assertEqual(item['modelo'], 'manual-model')
        self.assertEqual(item['local'], 'manual-location')
        self.assertFalse(item['is_core'])
        self.assertEqual(item['firmware_version'], 'firmware-local')
        self.assertNotIn('PRIVATE_DENIED_HOST', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_disabled_page_keeps_existing_data_without_sql(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch.object(reader, 'enabled') as enabled:
            result, manager, _, _ = self.view()
        fetch.assert_not_called()
        enabled.assert_not_called()
        self.assertEqual(result['regionais'][0]['warning'], 1)
        manager._carregar_switches_api.assert_not_called()

    def test_maintenance_and_diagnostic_text_are_preserved_and_counted(self):
        self.load()
        record = dict(self.record, status='maintenance', em_manutencao=True,
                      status_reason='planned-maintenance', status_details={'origin': 'local'})
        result, _, _, _ = self.view({'Switch A': record})
        self.assertEqual(result['regionais'][0]['maintenance'], 1)
        self.assertEqual(result['regionais'][0]['warning'], 0)
        self.assertEqual(result['regionais'][0]['switches'][0]['status_details'], record['status_details'])
        self.assertEqual(reader.read_audit_snapshot()['status_protegido_preservado'], 1)

    def test_existing_fallback_order_and_collection_trigger_remain_unchanged(self):
        for source in ('manager', 'operational', 'api'):
            kwargs = {'manager_records': [self.record]} if source == 'manager' else (
                {'operational': [self.record]} if source == 'operational' else {'api_records': [self.record]})
            with self.subTest(source=source):
                result, manager, _, _ = self.view({}, **kwargs)
                self.assertEqual(result['regionais'][0]['total_switches'], 1)
                self.assertEqual(manager._carregar_switches_api.call_count, int(source == 'api'))
                manager._carregar_switches.assert_not_called()

    def test_duplicate_ip_is_not_used_for_deduplication_or_sql_identity(self):
        result, _, _, _ = self.view({'A': self.record, 'B': dict(self.record, hostid='200')})
        self.assertEqual(result['regionais'][0]['total_switches'], 2)
        self.assertEqual({item['hostid'] for item in result['regionais'][0]['switches']}, {'100', '200'})

    def test_batch_is_single_and_empty_regions_keep_layout_without_io(self):
        namespace = {'switch_reader': reader}
        function = load_function('_projetar_switches_para_exibicao', namespace)
        records = {'REG_A': [self.record], 'REG_B': [], 'REG_C': [self.record]}
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            self.assertEqual(function(records), records)
        project.assert_called_once_with([self.record, self.record])
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(function({'REG_A': []}), {'REG_A': []})
        snapshot.assert_not_called()

    def test_same_time_conflict_is_not_mislabeled_as_sql(self):
        self.load()
        reader.project(dict(self.record, status='offline'))
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 1})

    def test_diagnostic_text_is_not_attributed_to_a_newer_sql_observation(self):
        self.load()
        record = dict(self.record, ultima_verificacao='2026-11-16T10:00:00',
                      status_reason='local-diagnostic-for-this-observation')
        self.assertEqual(reader.project(record), record)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 1})

    def test_audit_reads_web_process_telemetry_without_sql_and_sanitizes_output(self):
        self.load()
        reader.project(self.record)
        reader.project(dict(self.record, status='maintenance'))
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, redirect_output() as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        self.assertTrue(result['leitor_preparado'])
        self.assertFalse(result['postgresql_acessado'])
        self.assertEqual(result['leituras_observadas']['fontes'], {'postgresql': 1, 'cache_local': 1})
        self.assertEqual(result['leituras_observadas']['status_protegido_preservado'], 1)
        for value in ('PRIVATE', '192.0.2.1', 'Switch A'):
            self.assertNotIn(value, output.getvalue())

    def test_stale_future_and_malformed_telemetry_fail_closed(self):
        self.load()
        for changes in (
            {'consultado_em_utc': (self.now - timedelta(seconds=11)).isoformat()},
            {'consultado_em_utc': (self.now + timedelta(seconds=1)).isoformat()},
            {'leituras_observadas': []},
            {'leituras_observadas': {'superficie': 'switches', 'fontes': {'postgresql': True, 'cache_local': 0},
                                    'status_protegido_preservado': 0}},
        ):
            reader._publish_status('leitura_preparada', 1)
            status = json.loads(reader.STATUS_PATH.read_text())
            status.update(changes)
            reader.STATUS_PATH.write_text(json.dumps(status))
            with patch.object(audit, 'datetime', wraps=datetime) as clock, redirect_output() as output:
                clock.now.return_value = self.now
                self.assertEqual(audit.main([]), 0)
            self.assertFalse(json.loads(output.getvalue())['telemetria_disponivel'])

    def test_status_file_failure_discards_memory_and_preserves_local(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), \
                patch.object(reader, '_publish_status', side_effect=OSError('PRIVATE')):
            self.assertFalse(reader.refresh(MagicMock()))
        self.assertIsNone(reader._loaded_at)
        self.assertEqual(reader.project(self.record), self.record)

    def test_worker_is_singleton_and_never_starts_on_hml_or_other_computer(self):
        with patch.object(reader.threading, 'Thread') as thread:
            thread.return_value.is_alive.return_value = True
            first = reader.start_reader()
            self.assertIs(reader.start_reader(), first)
            thread.assert_called_once()
            thread.return_value.start.assert_called_once_with()
            self.assertTrue(thread.call_args.kwargs['daemon'])
        for machine, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader.threading, 'Thread') as thread:
                self.assertIsNone(reader.start_reader())
            thread.assert_not_called()

    def test_startup_hook_isolates_failure_without_leaking_details(self):
        tree = ast.parse((ROOT / 'run_web_service.py').read_text(encoding='utf-8-sig'))
        main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'main')
        block = next(node for node in ast.walk(main) if isinstance(node, ast.Try) and any(
            isinstance(item, ast.ImportFrom) and item.module == 'services.switch_reader' for item in node.body))
        code = compile(ast.Module(body=[block], type_ignores=[]), 'run_web_service.py', 'exec')
        logger = MagicMock()
        with patch.object(reader, 'start_reader') as start:
            exec(code, {'app': types.SimpleNamespace(logger=logger)})
        start.assert_called_once_with(logger)
        with patch.object(reader, 'start_reader', side_effect=RuntimeError('PRIVATE')):
            exec(code, {'app': types.SimpleNamespace(logger=logger)})
        self.assertNotIn('PRIVATE', str(logger.warning.call_args_list))


def redirect_output():
    return patch('sys.stdout', new_callable=io.StringIO)


if __name__ == '__main__':
    unittest.main()
