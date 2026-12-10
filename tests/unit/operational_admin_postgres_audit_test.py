"""Admin reconciliation never approves accounts or exports account identities."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_admin_postgres as audit
from tests.unit import operational_admin_shadow_test as fixtures


class AdminPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.snap = fixtures.snapshot(Path('PRIVATE_BASELINE'))
        catalog = self.snap.catalog
        self.source = (*catalog.hashes, catalog.source_timezone, catalog.published_at)
        self.devices = [(*row, True) for row in catalog.devices]
        self.observed = [(*row, True) for row in catalog.observed]
        self.approved = [(*row, True) for row in catalog.approved]
        self.differences = [(*row, True) for row in catalog.differences]
        self.marker = (self.snap.captured_at, self.snap.digest, self.snap.config_hash)

    def compare(self, **changes):
        return audit.compare_rows(changes.get('snapshot', self.snap),
                                  *(changes.get(name, getattr(self, name)) for name in
                                    ('source', 'devices', 'observed', 'approved', 'differences', 'marker')))

    def test_exact_comparison_keeps_three_account_sets_separate_and_private(self):
        result = self.compare()
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['comparacao_baseline_aprovada']['iguais'], 2)
        for value in ('PRIVATE', 'FGT_TEST', 'REG_TEST', '__fortimanager__'):
            self.assertNotIn(value, json.dumps(result))

    def test_marker_does_not_require_same_audit_capture_time(self):
        later = replace(self.snap, captured_at=self.snap.captured_at + timedelta(minutes=5))
        self.assertTrue(self.compare(snapshot=later)['conteudo_publicado_compativel_com_sql'])

    def test_equal_counts_and_marker_do_not_hide_changed_baseline(self):
        rows = deepcopy(self.approved)
        rows[0] = (rows[0][0], 'OTHER_PRIVATE', True)
        result = self.compare(approved=rows)
        self.assertFalse(result['conteudo_publicado_compativel_com_sql'])
        self.assertEqual(result['comparacao_baseline_aprovada']['ausentes_no_banco'], 1)

    def test_case_sensitive_accounts_are_not_merged(self):
        rows = deepcopy(self.observed)
        rows[0] = (rows[0][0], rows[0][1].lower(), rows[0][2], True)
        self.assertFalse(self.compare(observed=rows)['conteudo_publicado_compativel_com_sql'])

    def test_evidence_changes_are_detected_without_approving_cached_accounts(self):
        rows = deepcopy(self.observed)
        index = next(i for i, row in enumerate(rows) if row[2] == 'cache_sem_confirmacao_atual')
        rows[index] = (*rows[index][:2], 'consulta_valida_declarada', True)
        self.assertFalse(self.compare(observed=rows)['conteudo_publicado_compativel_com_sql'])

    def test_retained_accounts_only_allowed_for_incomplete_queries_with_old_evidence(self):
        old = ('__fortimanager__', 'OLD_PRIVATE', 'cache_sem_confirmacao_atual', True)
        result = self.compare(observed=[*self.observed, old])
        self.assertTrue(result['conteudo_publicado_compativel_com_sql'])
        self.assertFalse(result['conteudo_integral_confere'])
        self.assertEqual(result['comparacao_contas_observadas']['contas_anteriores_preservadas_sem_confirmacao_atual'], 1)
        for key, evidence in (('FGT_TEST', old[2]), ('__fortimanager__', 'consulta_valida_declarada')):
            self.assertFalse(self.compare(observed=[*self.observed, (key, old[1], evidence, True)])
                             ['conteudo_publicado_compativel_com_sql'])

    def test_preserved_last_success_is_not_reinterpreted_as_new_collection(self):
        rows = deepcopy(self.devices)
        index = next(i for i, row in enumerate(rows) if row[0] == '__fortimanager__')
        row = list(rows[index])
        row[-2] = self.snap.catalog.published_at - timedelta(days=1)
        rows[index] = tuple(row)
        result = self.compare(devices=rows)
        self.assertTrue(result['conteudo_publicado_compativel_com_sql'])
        self.assertFalse(result['conteudo_integral_confere'])
        self.assertEqual(result['comparacao_dispositivos']['datas_anteriores_preservadas'], 1)

    def test_full_device_metadata_binding_and_flags_are_checked(self):
        for index, value in ((1, 'OTHER'), (3, 'REG_OTHER'), (7, False), (12, self.snap.catalog.published_at)):
            rows = deepcopy(self.devices)
            position = next(i for i, row in enumerate(rows) if row[0] == 'FGT_TEST')
            row = list(rows[position])
            row[index] = value
            rows[position] = tuple(row)
            result = self.compare(devices=rows)
            self.assertFalse(result['conteudo_publicado_compativel_com_sql'])
            self.assertIn(audit.DEVICE_FIELDS[index], result['comparacao_dispositivos']['divergencias_por_campo'])

    def test_declared_differences_missing_records_and_orphans_are_not_adopted(self):
        self.assertFalse(self.compare(differences=[])['conteudo_publicado_compativel_com_sql'])
        result = self.compare(approved=[*self.approved, ('UNKNOWN_PRIVATE', 'USER_PRIVATE', True)])
        self.assertEqual(result['contas_ou_divergencias_sem_dispositivo_presente'], 1)
        self.assertFalse(result['conteudo_publicado_compativel_com_sql'])

    def test_historical_records_are_counted_but_not_adopted(self):
        result = self.compare(observed=[*self.observed, ('OLD_PRIVATE', 'USER_PRIVATE', 'cache_sem_confirmacao_atual', False)])
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['historicos_preservados']['contas_admins_observadas'], 1)

    def test_unrelated_firewall_bytes_do_not_invalidate_exact_bindings(self):
        source = list(self.source)
        source[2] = '0' * 64
        result = self.compare(source=source)
        self.assertTrue(result['conteudo_publicado_compativel_com_sql'])
        self.assertFalse(result['conteudo_integral_confere'])
        self.assertEqual(result['campos_da_fonte_divergentes'], ['firewalls_sha256'])
        source[1] = '0' * 64
        self.assertFalse(self.compare(source=source)['conteudo_publicado_compativel_com_sql'])

    def test_missing_changed_and_wrong_path_markers_do_not_approve_rows(self):
        for marker in (None, (self.marker[0], '0' * 64, self.marker[2]), (self.marker[0], self.marker[1], '0' * 64)):
            self.assertFalse(self.compare(marker=marker)['conteudo_publicado_compativel_com_sql'])

    def test_invalid_presence_duplicate_identity_unknown_evidence_and_future_clock_blocked(self):
        for rows in ([*self.observed, self.observed[0]], [(*self.observed[0][:-1], 1)],
                     [(*self.observed[0][:2], 'UNKNOWN', True)]):
            with self.assertRaises(ValueError):
                self.compare(observed=rows)
        with self.assertRaises(ValueError):
            self.compare(marker=(self.marker[0] + timedelta(days=1), *self.marker[1:]))
        rows = deepcopy(self.devices)
        row = list(rows[0])
        row[5] = 1
        rows[0] = tuple(row)
        with self.assertRaises(ValueError):
            self.compare(devices=rows)

    def test_queries_are_bulk_repeatable_read_only_without_commit(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.source, self.marker]
        cursor.fetchall.side_effect = [self.devices, self.observed, self.approved, self.differences]
        self.assertTrue(audit.inspect_rows(connection, self.snap)['conteudo_integral_confere'])
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(queries[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertTrue(all(query.startswith(('SET ', 'SELECT ')) for query in queries))
        connection.commit.assert_not_called()

    def test_cli_guards_context_before_access_and_sanitizes_errors(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'read_current_snapshot') as read, \
                    patch.object(audit, 'connect_collector') as connect, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
                read.assert_not_called()
                connect.assert_not_called()
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(audit, 'read_current_snapshot', return_value=self.snap), \
                patch.object(audit, 'connect_collector') as connect, \
                patch.object(audit, 'inspect_rows', return_value=self.compare()) as inspect, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            connect.assert_called_once_with(read_only=True)
            self.assertNotIn('PRIVATE', output.getvalue())
            inspect.side_effect = RuntimeError('SECRET_PRIVATE_DRIVER')
            output.seek(0)
            output.truncate(0)
            self.assertEqual(audit.main([]), 1)
            self.assertNotIn('SECRET_PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
