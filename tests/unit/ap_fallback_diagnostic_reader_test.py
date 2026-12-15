"""Fallback reasons are captured at projection time without changing adoption rules or leaking values."""

from copy import deepcopy
from datetime import datetime
import io
import json
import unittest
from unittest.mock import patch

from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from tests.unit import ap_reader_test as fixtures
from tests.unit import ap_notifications_reader_test as notices


class ApFallbackDiagnosticReaderTest(unittest.TestCase):
    setUp = fixtures.ApReaderTest.setUp
    prepare = fixtures.ApReaderTest.prepare
    enable = fixtures.ApReaderTest.enable
    load = fixtures.ApReaderTest.load

    def project(self, records, *, regional='REG_BAHIA', controller=None, surface='notificacoes'):
        return reader.project_records(records, regional=regional,
                                      controller=self.native['controller'] if controller is None else controller,
                                      maintenance_overlay=True, audit_surface=surface)

    def diagnostics(self, surface='notificacoes'):
        return reader.read_audit_snapshot()['por_superficie'][surface]

    def test_cohort_and_field_differences_are_recorded_at_projection_without_rewriting_records(self):
        self.load()
        records = [dict(self.record, coletado_em='2026-11-17T11:59:00Z'),
                   dict(self.record, coletado_em='2026-11-17T12:00:01Z'),
                   dict(self.record, firmware='SECRET_PRIVATE'), dict(self.record, em_manutencao=True), self.record]
        before = deepcopy(records)
        self.assertEqual(self.project(records), before)
        self.assertEqual(records, before)
        result = self.diagnostics()
        self.assertEqual(result['fontes'], {'postgresql': 1, 'cache_local': 4})
        self.assertEqual(result['fallbacks_por_motivo'], {
            'coleta_operacional_anterior_ao_sql': 1, 'coleta_operacional_posterior_ao_sql': 1,
            'conteudo_divergente_na_mesma_coleta': 1, 'status_protegido': 1,
        })
        self.assertEqual(result['divergencias_por_campo'], {'coletado_em': 2, 'firmware': 1})
        self.assertNotIn('SECRET_PRIVATE', repr(result))

    def test_diagnostics_do_not_change_private_projection_interface_or_result(self):
        self.load()
        for changes in ({}, {'clientes': 0}, {'status': 'maintenance'}, {'coletado_em': None},
                        {'site_id': 'OTHER'}, {'mac': 'invalid'}, {'coleta_status_confirmada': False}):
            record = dict(self.record, **changes)
            expected = reader._project_observation(record, self.snapshot, self.native['controller'], 'REG_BAHIA', True)
            diagnostic = {}
            actual = reader._project_observation(record, self.snapshot, self.native['controller'], 'REG_BAHIA', True,
                                                 diagnostic=diagnostic)
            self.assertEqual(actual, expected)
            if actual[1] == 'cache_local':
                self.assertIn(diagnostic['motivo'], reader.FALLBACK_REASONS)
                self.assertLessEqual(set(diagnostic['campos']), reader.DIAGNOSTIC_FIELDS)
            else:
                self.assertEqual(diagnostic, {})

    def test_old_reasons_survive_later_matching_samples_and_are_separate_per_surface(self):
        self.load()
        self.project([dict(self.record, clientes=999)])
        self.project([self.record])
        self.project([dict(self.record, em_manutencao=True)], surface='regionais')
        result = self.diagnostics()
        self.assertEqual(result['fontes'], {'postgresql': 1, 'cache_local': 1})
        self.assertEqual(result['fallbacks_por_motivo'], {'conteudo_divergente_na_mesma_coleta': 1})
        self.assertEqual(self.diagnostics('regionais')['fallbacks_por_motivo'], {'status_protegido': 1})
        self.assertEqual(self.diagnostics('antenas')['fallbacks_por_motivo'], {})
        result['fallbacks_por_motivo']['PRIVATE'] = 999
        self.assertNotIn('PRIVATE', self.diagnostics()['fallbacks_por_motivo'])

    def test_snapshot_disabled_expired_and_not_yet_loaded_count_unavailable_without_sql(self):
        for mode in ('unloaded', 'disabled', 'expired'):
            if mode != 'unloaded':
                self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'monotonic', return_value=111), patch.object(reader, 'fetch_snapshot') as fetch:
                self.project([self.record])
            fetch.assert_not_called()
        self.assertEqual(self.diagnostics()['fallbacks_por_motivo'], {'snapshot_indisponivel': 3})

    def test_identity_binding_and_confirmation_have_static_reasons_not_values(self):
        self.load()
        for changes in ({'mac': None}, {'mac': '00:11:22:33:44:66'}, {'site_id': 'OTHER_PRIVATE'},
                        {'regional': 'REG_OTHER'}, {'coleta_status_confirmada': False}):
            self.project([dict(self.record, **changes)])
        result = self.diagnostics()
        self.assertEqual(result['fallbacks_por_motivo'], {
            'mac_invalido': 1, 'identidade_fora_da_publicacao': 1, 'vinculo_divergente': 2, 'coleta_nao_confirmada': 1})
        self.assertEqual(result['divergencias_por_campo'], {'site_id': 1, 'regional': 1})
        self.assertNotIn('PRIVATE', repr(result))

    def test_site_names_follow_native_edge_whitespace_normalization_without_rewriting_source(self):
        self.load()
        records = [dict(self.record, site=label) for label in (' V021_BAHIA', 'V021_BAHIA ', '\tV021_BAHIA\n')]
        before = deepcopy(records)
        self.assertEqual(self.project(records), before)
        self.assertEqual(records, before)
        self.assertEqual(self.diagnostics()['fontes'], {'postgresql': 3, 'cache_local': 0})
        self.assertEqual(self.diagnostics()['fallbacks_por_motivo'], {})

    def test_site_normalization_does_not_guess_aliases_case_internal_spaces_or_invalid_text(self):
        self.load()
        records = [dict(self.record, site=label) for label in (
            'v021_bahia', 'V021_ BAHIA', 'REG_BAHIA', 'OTHER_SITE', '', None, True, 'V021_BAHIA\x00', ' ' * 241)]
        self.assertEqual(self.project(records), records)
        self.assertEqual(self.diagnostics()['fontes'], {'postgresql': 0, 'cache_local': len(records)})

    def test_trimmed_site_does_not_bypass_identity_controller_evidence_or_protection_checks(self):
        self.load()
        records = [{**self.record, 'site': ' V021_BAHIA ', **changes} for changes in (
            {'site_id': 'OTHER'}, {'mac': '00:11:22:33:44:66'}, {'regional': 'REG_OTHER'},
            {'codigo_regional': 'REG_OTHER'}, {'controladora_id': 'OTHER'},
            {'coleta_status_confirmada': False}, {'em_manutencao': True}, {'status': 'inativo'},
            {'coletado_em': '2026-11-17T11:59:00Z'}, {'coletado_em': '2026-11-17T12:00:01Z'},
            {'clientes': 99}, {'firmware': 'OTHER'})]
        self.assertEqual(self.project(records), records)
        record = dict(self.record, site=' V021_BAHIA ')
        self.assertEqual(self.project([record], controller={'ip': '192.0.2.99', 'porta': 8443}), [record])
        self.assertEqual(self.diagnostics()['fontes']['postgresql'], 0)

    def test_controller_scope_invalid_structure_and_future_clock_have_static_reasons(self):
        self.load()
        self.project([self.record], controller={'ip': '192.0.2.99', 'porta': 8443})
        self.project([self.record], regional='')
        self.project([dict(self.record, status='invalid')])
        self.project([dict(self.record, coletado_em='2099-01-01T00:00:00Z')])
        self.project([dict(self.record, coletado_em=None)])
        self.assertEqual(self.diagnostics()['fallbacks_por_motivo'], {
            'controladora_divergente': 1, 'escopo_invalido': 1, 'estrutura_invalida': 1,
            'horario_ausente_ou_futuro': 2})

    def test_default_surface_and_all_fallbacks_have_one_primary_reason_each(self):
        self.load()
        self.project([self.record, dict(self.record, em_manutencao=True), dict(self.record, uptime=999)], surface='antenas')
        observed = reader.read_audit_snapshot()
        self.assertEqual(observed['fallbacks_por_motivo'], {
            'status_protegido': 1, 'conteudo_divergente_na_mesma_coleta': 1})
        self.assertEqual(sum(observed['fallbacks_por_motivo'].values()), observed['fontes']['cache_local'])
        self.assertEqual(observed['divergencias_por_campo'], {'uptime_segundos': 1})

    def test_status_and_audit_export_only_aggregate_counters_without_sql(self):
        self.load()
        self.project([dict(self.record, firmware='SECRET_PRIVATE')])
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result['leituras_observadas']['por_superficie']['notificacoes']['divergencias_por_campo'],
                         {'firmware': 1})
        for sensitive in ('PRIVATE', self.record['mac'], self.record['ip']):
            self.assertNotIn(sensitive, output.getvalue())
            self.assertNotIn(sensitive, reader.STATUS_PATH.read_text())

    def test_audit_accepts_legacy_status_and_rejects_unknown_negative_boolean_and_excess_counts(self):
        legacy = {'fontes': {'postgresql': 1, 'cache_local': 2}}
        self.assertEqual(audit._safe_diagnostics(legacy), {'fallbacks_por_motivo': {}, 'divergencias_por_campo': {}})
        for changes in ({'fallbacks_por_motivo': {'PRIVATE': 1}}, {'divergencias_por_campo': {'password': 1}},
                        {'fallbacks_por_motivo': {'status_protegido': True}},
                        {'divergencias_por_campo': {'firmware': -1}},
                        {'fallbacks_por_motivo': {'status_protegido': 3}},
                        {'fallbacks_por_motivo': {'status_protegido': 2, 'mac_invalido': 1}}):
            with self.assertRaises(ValueError):
                audit._safe_diagnostics({**legacy, **changes})

    def test_notification_ids_clock_and_user_read_state_remain_unchanged_with_diagnostics(self):
        notices.ApNotificationsReaderTest.setUp(self)
        notices.ApNotificationsReaderTest.offline(self)
        record = dict(self.record, regional='REG_BAHIA', changed_at='original-event-clock')
        initial = notices.ApNotificationsReaderTest.notices(self, [record])[0]
        notice_id = initial['notifications'][0]['id']
        self.center.mark_notifications_seen('user', [notice_id], self.notice_path)
        self.load()
        changed = dict(record, firmware='LOCAL_PRIVATE')
        result = notices.ApNotificationsReaderTest.notices(self, [changed])[0]
        self.assertEqual(result['notifications'][0]['id'], notice_id)
        self.assertEqual(result['notifications'][0]['occurred_at'], record['changed_at'])
        self.assertEqual(result['unread_count'], 0)
        self.assertEqual(self.diagnostics()['fallbacks_por_motivo'], {
            'snapshot_indisponivel': 1, 'conteudo_divergente_na_mesma_coleta': 1})


if __name__ == '__main__':
    unittest.main()
