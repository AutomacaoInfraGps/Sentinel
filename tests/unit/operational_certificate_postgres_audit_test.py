"""Legacy certificate reconciliation is aggregate-only and never infers origin."""

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_certificate_postgres as audit

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def raw(**changes):
    return json.dumps({'thumbprint': 'A' * 40, 'subject': 'PRIVATE_SUBJECT',
                       'issuer': 'PRIVATE_ISSUER', 'notAfter': '2027-01-01T00:00:00Z', **changes}).encode()


class CertificatePostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.catalog = audit.build_certificate_catalog(raw())
        self.source = (audit.SOURCE_ID, self.catalog.source_sha256, self.catalog.digest,
                       False, None, None, None, None)
        self.rows = list(self.catalog.rows)

    def compare(self, **changes):
        return audit.compare_rows(self.catalog, changes.get('source', self.source),
                                  changes.get('rows', self.rows), NOW)

    def test_equal_metadata_without_exporting_identity_or_claiming_trust(self):
        result = self.compare()
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertFalse(result['origem_confirmada'])
        self.assertTrue(result['confianca_criptografica_ou_uso_nao_validados'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertNotIn('A' * 40, json.dumps(result))

    def test_same_counts_do_not_hide_changed_fields(self):
        for index, value in ((0, 2), (3, 'OTHER_PRIVATE'), (4, 'OTHER_PRIVATE')):
            row = list(self.rows[0])
            row[index] = value
            result = self.compare(rows=[row])
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertEqual(result['comparacao_metadados']['divergencias_por_campo'], {audit.FIELDS[index]: 1})

    def test_missing_extra_and_different_thumbprint_not_merged_by_subject(self):
        extra = list(audit.build_certificate_catalog(raw(thumbprint='B' * 40)).rows[0])
        extra[0] = 2
        for rows, missing, surplus in (([], 1, 0), ([extra], 1, 1), ([*self.rows, extra], 0, 1)):
            result = self.compare(rows=rows)['comparacao_metadados']
            self.assertEqual(result['ausentes_no_banco'], missing)
            self.assertEqual(result['presentes_fora_do_relatorio'], surplus)
            self.assertFalse(result['conteudo_confere'])

    def test_duplicate_order_or_thumbprint_blocked(self):
        extra = audit.build_certificate_catalog(raw(thumbprint='B' * 40)).rows[0]
        for rows in (self.rows * 2, [*self.rows, extra]):
            with self.assertRaises(ValueError):
                self.compare(rows=rows)

    def test_sql_typed_expiration_and_normalization_must_match_text(self):
        for index, value in ((2, 'B' * 40), (6, NOW), (6, NOW.replace(tzinfo=None)),
                             (0, True), (0, 0), (3, ' PRIVATE_SUBJECT ')):
            row = list(self.rows[0])
            row[index] = value
            with self.assertRaises(ValueError):
                self.compare(rows=[row])

    def test_source_hash_drift_reported_separately(self):
        for index in (1, 2):
            source = list(self.source)
            source[index] = '0' * 64
            result = self.compare(source=source)
            self.assertTrue(result['comparacao_metadados']['conteudo_confere'])
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertEqual(result['campos_da_fonte_divergentes'], [audit.SOURCE_FIELDS[index]])

    def test_source_unknown_origin_cannot_be_upgraded_or_filled(self):
        for index, value in ((0, 'OTHER'), (1, 'invalid'), (3, True), (3, 0),
                             (4, 'PRIVATE_HOST'), (5, 'MY'), (6, 'REG_PRIVATE'), (7, NOW)):
            source = list(self.source)
            source[index] = value
            with self.assertRaises(ValueError):
                self.compare(source=source)
        with self.assertRaises(ValueError):
            self.compare(source=None)

    def test_expired_is_only_a_temporal_classification(self):
        catalog = audit.build_certificate_catalog(raw(notAfter='2020-01-01T00:00:00Z'))
        source = (audit.SOURCE_ID, catalog.source_sha256, catalog.digest, False, None, None, None, None)
        result = audit.compare_rows(catalog, source, catalog.rows, NOW)
        self.assertEqual(result['validade_apenas_temporal_no_relatorio'], {'expirado': 1})
        self.assertTrue(result['conteudo_integral_confere'])

    def test_bulk_sql_read_only_no_writes(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.source]
        cursor.fetchall.return_value = self.rows
        self.assertEqual(audit.read_rows(connection), (self.source, self.rows))
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn('READ ONLY', queries[0])
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in queries))
        connection.commit.assert_not_called()

    def test_cli_guard_before_source_and_sql(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read, patch.object(audit, 'connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
                read.assert_not_called()
                connect.assert_not_called()

    def test_cli_stable_read_and_safe_errors(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(Path, 'read_bytes', return_value=raw()) as read, \
                patch.object(audit, 'connect_collector') as connect, \
                patch.object(audit, 'read_rows', return_value=(self.source, self.rows)), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            connect.assert_called_once_with(read_only=True)
            self.assertTrue(json.loads(output.getvalue())['conteudo_integral_confere'])
            self.assertNotIn('PRIVATE', output.getvalue())
            for side_effect in ([raw(), raw(issuer='OTHER_PRIVATE')], RuntimeError('SECRET_PRIVATE')):
                read.side_effect = side_effect
                output.seek(0)
                output.truncate(0)
                self.assertEqual(audit.main([]), 1)
                self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
