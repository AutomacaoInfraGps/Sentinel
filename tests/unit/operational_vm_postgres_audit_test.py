"""VM registration audits preserve unknown state, explicit scope and private source data."""

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_vm_postgres as audit
from tests.unit import operational_vm_catalog_test as fixtures

NOW = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)


class VMPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.catalog = fixtures.build()
        self.source = (self.catalog.source_sha256, self.catalog.regionals_sha256,
                       self.catalog.source_timezone, self.catalog.digest)
        self.rows = list(self.catalog.rows)
        self.parents = [(code, True) for code in self.catalog.regional_codes]

    def compare(self, **changes):
        return audit.compare_rows(changes.get('catalog', self.catalog), changes.get('source', self.source),
                                  changes.get('rows', self.rows), changes.get('parents', self.parents), NOW)

    def test_full_registration_and_unknown_state_match_without_exporting_access_or_identity(self):
        result = self.compare()
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['por_status_declarado_no_banco'], {'unknown': 1})
        self.assertEqual(result['sem_verificacao_no_banco'], 1)
        self.assertTrue(result['status_declarado_nao_comprova_estado_do_hipervisor'])
        for value in ('PRIVATE', '192.0.2.1', 'REG_RIO_DE_JANEIRO'):
            self.assertNotIn(value, json.dumps(result))

    def test_equal_counts_do_not_hide_changed_metadata(self):
        for index, value in ((1, 'OTHER_PRIVATE'), (2, '192.0.2.2'), (6, 'DESCRIPTION_PRIVATE')):
            row = list(self.rows[0])
            row[index] = value
            result = self.compare(rows=[tuple(row)])
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertEqual(result['comparacao_cadastro']['divergencias_por_campo'], {audit.FIELDS[index]: 1})
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_status_change_is_a_declared_difference_not_proof_of_real_hypervisor_state(self):
        row = list(self.rows[0])
        row[7] = 'running'
        result = self.compare(rows=[tuple(row)])
        self.assertTrue(result['comparacao_cadastro']['conteudo_confere'])
        self.assertFalse(result['comparacao_declaracoes']['conteudo_confere'])
        self.assertEqual(result['comparacao_declaracoes']['divergencias_por_campo'], {'status_declarado': 1})
        self.assertTrue(result['status_declarado_nao_comprova_estado_do_hipervisor'])

    def test_absent_verification_is_not_filled_from_audit_clock(self):
        self.assertEqual(self.rows[0][8], None)
        row = list(self.rows[0])
        row[8] = NOW - timedelta(minutes=1)
        result = self.compare(rows=[tuple(row)])
        self.assertEqual(result['sem_verificacao_no_cadastro'], 1)
        self.assertEqual(result['sem_verificacao_no_banco'], 0)
        self.assertFalse(result['comparacao_declaracoes']['conteudo_confere'])
        self.assertTrue(result['verificacao_declarada_nao_comprova_coleta_real'])

    def test_exact_id_required_same_ip_never_merges_vm_with_another_registration(self):
        row = list(self.rows[0])
        row[0] = 'OTHER_PRIVATE'
        result = self.compare(rows=[tuple(row)])
        self.assertEqual(result['comparacao_cadastro']['ausentes_no_banco'], 1)
        self.assertEqual(result['comparacao_cadastro']['presentes_fora_do_cadastro'], 1)
        self.assertFalse(result['servidores_fundidos'])

    def test_only_existing_approved_rj_binding_accepted_without_regional_inference(self):
        row = list(self.rows[0])
        for index, value in ((3, 'REG_OTHER'), (4, 'RG_RIO_DE_JANEIRO'), (5, 'codigo_exato_aprovado')):
            invalid = row.copy()
            invalid[index] = value
            with self.assertRaises(ValueError):
                self.compare(rows=[tuple(invalid)])

    def test_missing_or_inactive_parent_and_extra_sql_records_are_reported_not_removed(self):
        for parents in ([], [(self.parents[0][0], False)]):
            result = self.compare(parents=parents)
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertEqual(result['vms_sem_regional_presente'], 1)
        row = list(self.rows[0])
        row[0], row[2] = 'OLD_PRIVATE', '192.0.2.2'
        result = self.compare(rows=[*self.rows, tuple(row)])
        self.assertEqual(result['comparacao_cadastro']['presentes_fora_do_cadastro'], 1)
        self.assertFalse(result['conteudo_integral_confere'])

    def test_source_hash_and_timezone_are_compared_without_reinterpreting_time(self):
        for index, value in ((0, '0' * 64), (1, '0' * 64), (2, 'America/Sao_Paulo'), (3, '0' * 64)):
            source = list(self.source)
            source[index] = value
            result = self.compare(source=source)
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertEqual(result['campos_da_fonte_divergentes'], [audit.SOURCE_FIELDS[index]])

    def test_invalid_status_clock_address_and_duplicate_id_or_ip_are_blocked(self):
        for index, value in ((7, 'PRIVATE_STATUS'), (8, NOW + timedelta(days=1)),
                             (8, NOW.replace(tzinfo=None)), (2, False), (2, 'invalid')):
            row = list(self.rows[0])
            row[index] = value
            with self.assertRaises(ValueError):
                self.compare(rows=[tuple(row)])
        with self.assertRaises(ValueError):
            self.compare(rows=self.rows * 2)
        row = list(self.rows[0])
        row[0] = 'OTHER_PRIVATE'
        with self.assertRaises(ValueError):
            self.compare(rows=[*self.rows, tuple(row)])

    def test_query_plan_is_bulk_repeatable_read_only_without_updates_or_commit(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.source]
        cursor.fetchall.side_effect = [self.rows, self.parents]
        self.assertEqual(audit.read_rows(connection), (self.source, self.rows, self.parents))
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(queries[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in queries))
        connection.commit.assert_not_called()

    def test_cli_guard_before_file_or_sql_access(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read, patch.object(audit, 'connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
                read.assert_not_called()
                connect.assert_not_called()

    def test_cli_uses_sql_declared_timezone_preserves_source_bytes_and_sanitizes_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'data').mkdir()
            source = root / 'data/vms.json'
            regional = root / 'estrutura_regionais.json'
            source.write_text(json.dumps([fixtures.vm()]))
            regional.write_text(json.dumps(fixtures.REGIONS))
            before = source.read_bytes(), regional.read_bytes()
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(audit, 'ROOT', root), patch.object(audit, 'connect_collector') as connect, \
                    patch.object(audit, 'read_rows', return_value=(self.source, self.rows, self.parents)) as read, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main([]), 0)
                connect.assert_called_once_with(read_only=True)
                self.assertTrue(json.loads(output.getvalue())['conteudo_integral_confere'])
                self.assertNotIn('PRIVATE', output.getvalue())
                read.side_effect = RuntimeError('SECRET_PRIVATE_DRIVER')
                output.seek(0)
                output.truncate(0)
                self.assertEqual(audit.main([]), 1)
                self.assertNotIn('PRIVATE', output.getvalue())
            self.assertEqual(before, (source.read_bytes(), regional.read_bytes()))


if __name__ == '__main__':
    unittest.main()
