"""Firewall HTML pilot preserves collection, license clocks, maintenance and raw metadata."""

import ast
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, current_app, request

from scripts.database import audit_firewall_reader as audit
from services import firewall_reader as reader
from services.firewall_licenses import license_alert_flags
from services.regional_structure_repository import RegionalStructureError
from tests.unit import firewall_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class FirewallPageReaderTest(unittest.TestCase):
    setUp = fixtures.FirewallReaderTest.setUp
    prepare = fixtures.FirewallReaderTest.prepare
    enable = fixtures.FirewallReaderTest.enable
    load = fixtures.FirewallReaderTest.load

    def view(self, *, records=None, operational=False, return_data=False, force=False, allowed=None, maintenance=False,
             unavailable=False, no_cache=False):
        records = deepcopy([self.record] if records is None else records)
        cache = dict(deepcopy(self.payload), firewalls_por_regional={
            'REG_PRIVATE': records,
            'REG_DENIED': [dict(self.record, serial='DENIED_SERIAL', nome='DENIED_NAME')],
        })
        before = deepcopy(cache)
        permitted = set(['REG_PRIVATE'] if allowed is None else allowed)
        filtering = MagicMock(side_effect=lambda groups: {code: items for code, items in groups.items() if code in permitted})
        fresh = MagicMock(return_value=[dict(item, regional='REG_PRIVATE', status='warning') for item in records]
                         if operational else [])
        client = MagicMock(side_effect=RuntimeError('synthetic refresh failure'))
        save = MagicMock()
        flash = MagicMock()
        def apply(items, hosts, **kwargs):
            if not maintenance:
                return items
            return [dict(item, em_manutencao=True, status_disponibilidade='maintenance') for item in items]
        namespace = {
            'datetime': datetime, 'deepcopy': deepcopy, 'request': request, 'current_app': current_app,
            '_FIREWALL_ALERTA_DIAS': 60, 'license_alert_flags': license_alert_flags,
            '_fresh_operational_records': fresh, '_carregar_cache_dashboard': MagicMock(return_value=None if no_cache else cache),
            '_filter_regional_dict_for_current_user': filtering,
            'gerenciador_switches': MagicMock(), 'apply_device_maintenance': apply,
            '_maintenance_for_display': MagicMock(return_value=None if unavailable else []),
            'RegionalStructureError': RegionalStructureError,
            'format_firmware': lambda firmware: firmware,
            'assess_firewall_release': lambda *args: {'state': 'unavailable', 'checked_at_display': 'original'},
            '_get_fortimanager_adom': lambda: 'synthetic', 'FortiManagerClient': client,
            '_salvar_cache_dashboard': save, 'flash': flash,
            'render_template': lambda template, **context: context,
        }
        for name in ('_status_firewall_disponibilidade', '_recalcular_totais_firewalls', '_projetar_firewalls_pagina'):
            load_function(name, namespace)
        function = load_function('listar_firewalls', namespace)
        with Flask(__name__).test_request_context('/firewalls?refresh=1' if force else '/firewalls'), \
                patch('sys.stdout', new_callable=io.StringIO):
            result = function(return_data=return_data)
        if not force and not return_data:
            namespace['gerenciador_switches'].obter_hosts_em_manutencao_direta.assert_not_called()
        if not return_data:
            self.assertEqual(cache, before)
        return result, fresh, filtering, client, save, flash

    def test_normal_navigation_without_inventory_never_starts_fortimanager_collection(self):
        result, _, _, client, save, flash = self.view(no_cache=True)
        client.assert_not_called()
        save.assert_not_called()
        flash.assert_called_once()
        self.assertEqual(result['firewalls_por_regional'], {})

    def test_unavailable_maintenance_preserves_existing_overlay_without_network(self):
        record = dict(self.record, em_manutencao=True, status_disponibilidade='maintenance')
        result, _, _, client, _, _ = self.view(records=[record], unavailable=True)
        client.assert_not_called()
        item = result['firewalls_por_regional']['REG_PRIVATE'][0]
        self.assertTrue(item['em_manutencao'])
        self.assertEqual(item['status_disponibilidade'], 'maintenance')

    def test_page_filters_before_projection_formats_existing_data_and_never_opens_sql(self):
        self.load()
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, _, filtering, client, save, flash = self.view()
        fetch.assert_not_called()
        client.assert_not_called()
        save.assert_not_called()
        flash.assert_not_called()
        filtering.assert_called_once()
        project.assert_called_once_with([self.record], regional='REG_PRIVATE', operational=False)
        self.assertEqual(result['total_firewalls'], 1)
        self.assertNotIn('DENIED_NAME', repr(result))
        self.assertEqual(result['cache_atualizado_em'], self.payload['atualizado_em'])
        self.assertIsNotNone(result['firewalls_por_regional']['REG_PRIVATE'][0]['ultima_verificacao_formatada'])
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_operational_snapshot_keeps_priority_and_validates_derived_status_separately(self):
        self.record['status'] = 'up'
        self.prepare()
        self.load()
        result, fresh, _, client, _, _ = self.view(operational=True)
        fresh.assert_called_once_with('firewalls')
        client.assert_not_called()
        self.assertEqual(result['firewalls_por_regional']['REG_PRIVATE'][0]['status'], 'warning')
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 1)

    def test_operational_mode_does_not_hide_conflicting_status_or_license_evidence(self):
        self.record['status'] = 'up'
        self.prepare()
        self.load()
        for record in (dict(self.record, status='offline'),
                       dict(self.record, status='warning', licencas=[dict(self.record['licencas'][0], dias_restantes=99)])):
            result = reader.project_records([record], regional='REG_PRIVATE', operational=True)
            self.assertEqual(result, [record])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_empty_scope_and_empty_inventory_do_not_consult_memory(self):
        self.load()
        for options in ({'allowed': []}, {'records': []}):
            with patch.object(reader, '_batch_snapshot') as snapshot:
                result, _, _, _, _, _ = self.view(**options)
            snapshot.assert_not_called()
            self.assertEqual(result['total_firewalls'], 0)

    def test_maintenance_is_applied_before_sql_projection(self):
        self.load()
        result, _, _, _, _, _ = self.view(maintenance=True)
        self.assertEqual(result['total_firewalls_maintenance'], 1)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 1})

    def test_background_return_data_path_never_projects_sql(self):
        self.load()
        with patch.object(reader, 'project_records') as project:
            result, _, _, client, save, _ = self.view(return_data=True)
        project.assert_not_called()
        client.assert_not_called()
        save.assert_not_called()
        self.assertIn('firewalls_por_regional', result)

    def test_failed_explicit_refresh_reuses_old_cache_without_restamping_or_hiding_stale_firmware(self):
        self.load()
        record = dict(self.record, firmware_update={'state': 'update', 'stale': False, 'checked_at_display': 'original'})
        result, fresh, _, client, save, flash = self.view(records=[record], force=True)
        fresh.assert_not_called()
        client.assert_called_once()
        save.assert_not_called()
        flash.assert_called_once()
        firewall = result['firewalls_por_regional']['REG_PRIVATE'][0]
        self.assertTrue(firewall['firmware_update']['stale'])
        self.assertEqual(firewall['firmware_update']['checked_at_display'], 'original')
        self.assertEqual(firewall['ultima_verificacao'], self.record['ultima_verificacao'])
        self.assertEqual(result['cache_atualizado_em'], self.payload['atualizado_em'])

    def test_failed_background_refresh_does_not_project_or_write_cache(self):
        self.load()
        with patch.object(reader, 'project_records') as project:
            result, _, _, client, save, _ = self.view(force=True, return_data=True)
        project.assert_not_called()
        client.assert_called_once()
        save.assert_not_called()
        self.assertFalse(result['success'])

    def test_disabled_expired_and_failed_projection_preserve_local_page(self):
        result, _, _, _, _, _ = self.view()
        self.assertEqual(result['total_firewalls'], 1)
        self.load()
        with patch.object(reader, 'monotonic', return_value=111):
            result, _, _, _, _, _ = self.view()
        self.assertEqual(result['total_firewalls'], 1)
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            result, _, _, _, _, flash = self.view()
        flash.assert_not_called()
        self.assertEqual(result['total_firewalls'], 1)

    def test_metadata_raw_diagnostics_firmware_assessment_and_clock_formats_are_preserved(self):
        self.load()
        record = dict(self.record, firmware_update={'state': 'current', 'checked_at': 'original'},
                      status_details={'original': True}, credential_ref='SECRET',
                      licencas=[dict(self.record['licencas'][0], motivo='original', detalhe={'raw': True})])
        projected = reader.project_records([record], regional='REG_PRIVATE')[0]
        self.assertEqual(projected, record)
        self.assertIsNot(projected['licencas'][0], record['licencas'][0])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 1)

    def test_zero_day_unknown_expiry_and_previous_license_evidence_keep_existing_alert_rules(self):
        baseline = deepcopy(self.record['licencas'][0])
        for changes in ({}, {'expiracao': None}, {'expiracao': None, 'dias_restantes': 365},
                        {'dados_anteriores': True, 'status': 'indisponivel',
                         'ultima_coleta_valida': '2026-12-01T10:00:00-03:00'}):
            self.record['licencas'][0] = dict(baseline, **changes)
            self.prepare()
            self.load()
            result, _, _, _, _, _ = self.view()
            license = result['firewalls_por_regional']['REG_PRIVATE'][0]['licencas'][0]
            expected = license_alert_flags(self.record['licencas'][0])
            for key in expected:
                self.assertEqual(license[key], expected[key])
            self.assertEqual(license.get('expiracao'), self.record['licencas'][0].get('expiracao'))
            self.assertEqual(license.get('ultima_coleta_valida'), self.record['licencas'][0].get('ultima_coleta_valida'))

    def test_distinct_observations_identity_metadata_and_license_membership_stay_local(self):
        self.load()
        for changes in ({'ultima_verificacao': '2026-12-08T13:58:00'},
                        {'ultima_verificacao': '2026-12-08T14:00:00'}, {'serial': 'OTHER'},
                        {'status': 'offline'}, {'firmware': 'OTHER'}, {'ip': '192.0.2.99'},
                        {'licencas': []}, {'ativo': False}, {'em_manutencao': True}):
            record = dict(self.record, **changes)
            self.assertEqual(reader.project_records([record], regional='REG_PRIVATE'), [record])
        self.assertEqual(reader.read_audit_snapshot()['fontes']['postgresql'], 0)

    def test_batch_checks_memory_once_and_does_not_query_sql(self):
        self.load()
        with patch.object(reader, 'enabled', return_value=True) as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            records = [deepcopy(self.record) for _ in range(49)]
            self.assertEqual(reader.project_records(records, regional='REG_PRIVATE'), records)
        enabled.assert_called_once()
        fetch.assert_not_called()
        self.assertEqual(reader.project_records([]), [])

    def test_worker_is_singleton_daemon_and_refuses_hml(self):
        with patch.object(reader.threading, 'Thread') as thread:
            worker = reader.start_reader()
            self.assertIs(reader.start_reader(), worker)
            thread.assert_called_once()
            worker.start.assert_called_once()
            self.assertTrue(thread.call_args.kwargs['daemon'])
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), patch.object(reader.threading, 'Thread') as thread:
            self.assertIsNone(reader.start_reader())
        thread.assert_not_called()

    def test_disabled_worker_has_no_sql_and_creates_no_status(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
        fetch.assert_not_called()
        self.assertFalse(self.status.exists())

    def test_status_write_failure_clears_memory_and_removes_temporary_files(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), \
                patch.object(reader.os, 'replace', side_effect=OSError('SECRET')):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_status_audit_exports_recent_aggregate_counts_only_without_sql_or_writes(self):
        self.load()
        reader.project_records([self.record], regional='REG_PRIVATE')
        reader._publish_status('leitura_preparada', 1)
        status = json.loads(self.status.read_text())
        status['consultado_em_utc'] = datetime.now(timezone.utc).isoformat()
        status['PRIVATE'] = 'SECRET'
        self.status.write_text(json.dumps(status))
        before = self.status.read_bytes()
        with patch('sys.stdout', new_callable=io.StringIO) as output, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['leitor_preparado'])
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 1)
        self.assertNotIn('SECRET', output.getvalue())
        self.assertEqual(before, self.status.read_bytes())

    def test_audit_refuses_stale_future_naive_and_invalid_counter_publications(self):
        self.load()
        status = json.loads(self.status.read_text())
        for changes in ({'consultado_em_utc': '2000-01-01T00:00:00Z'},
                        {'consultado_em_utc': '2999-01-01T00:00:00Z'}, {'consultado_em_utc': '2026-12-08T14:00:00'},
                        {'leituras_observadas': {'superficie': 'firewalls', 'fontes': {'postgresql': True, 'cache_local': 0}}}):
            self.status.write_text(json.dumps(dict(status, **changes)))
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main([]), 0)
            self.assertFalse(json.loads(output.getvalue())['telemetria_disponivel'])

    def test_startup_hook_is_optional_and_successful_collection_is_saved_before_projection(self):
        root = Path(__file__).resolve().parents[2]
        startup = (root / 'run_web_service.py').read_text(encoding='utf-8-sig')
        self.assertIn('from services.firewall_reader import start_reader as start_firewall_reader', startup)
        self.assertIn('start_firewall_reader(app.logger)', startup)
        tree = ast.parse((root / 'web_config.py').read_text(encoding='utf-8-sig'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'listar_firewalls')
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
        save = next(node for node in calls if node.func.id == '_salvar_cache_dashboard')
        project = max(node.lineno for node in calls if node.func.id == '_projetar_firewalls_pagina')
        self.assertLess(save.lineno, project)


if __name__ == '__main__':
    unittest.main()
