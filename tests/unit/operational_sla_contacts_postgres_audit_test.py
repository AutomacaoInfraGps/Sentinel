"""SLA audit compares personal data internally and exports only aggregate diagnostics."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_sla_contacts_postgres as audit
from tests.unit import operational_sla_contacts_shadow_test as fixtures


class SlaContactsPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        fixtures.ContactShadowTests.setUp(self)
        catalog = self.snap.catalog
        self.source = (catalog.sheet, catalog.workbook_sha256, catalog.regionals_sha256)
        self.assignments = [(*row, True) for row in catalog.assignments]
        self.contacts = [(*row, True) for row in catalog.contacts]
        self.parents = [(code, True) for code in catalog.regional_codes]
        self.marker = (self.snap.captured_at, self.snap.digest, self.snap.config_hash)

    def compare(self, **changes):
        return audit.compare_rows(changes.get('snapshot', self.snap),
                                  *(changes.get(name, getattr(self, name)) for name in
                                    ('source', 'assignments', 'contacts', 'parents', 'marker')))

    def test_exact_content_verifies_assignment_person_role_source_and_marker_without_pii(self):
        result = self.compare()
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['por_papel_no_banco'], {'diretor': 1})
        for value in ('PRIVATE', 'Contacts', 'REG_BAHIA', str(self.root), '@'):
            self.assertNotIn(value, json.dumps(result))

    def test_audit_capture_time_is_independent_of_the_last_successful_sync(self):
        later = replace(self.snap, captured_at=self.snap.captured_at + timedelta(minutes=5))
        self.assertTrue(self.compare(snapshot=later)['conteudo_integral_confere'])

    def test_same_counts_and_marker_never_hide_changed_name_or_email(self):
        for index in (2, 3):
            row = list(self.contacts[0])
            row[index] = 'CHANGED_PRIVATE'
            result = self.compare(contacts=[tuple(row)])
            self.assertFalse(result['conteudo_publicado_compativel_com_sql'])
            self.assertEqual(result['comparacao_contatos_por_papel']['divergencias_por_campo'],
                             {audit.CONTACT_FIELDS[index]: 1})
            self.assertNotIn('CHANGED_PRIVATE', json.dumps(result))

    def test_same_person_in_another_role_is_not_merged_or_adopted(self):
        row = list(self.contacts[0])
        row[1] = 'apoio_1'
        result = self.compare(contacts=[tuple(row)])
        self.assertEqual(result['comparacao_contatos_por_papel']['ausentes_no_banco'], 1)
        self.assertEqual(result['comparacao_contatos_por_papel']['presentes_fora_da_publicacao'], 1)
        self.assertFalse(result['conteudo_integral_confere'])

    def test_every_assignment_field_is_compared_without_changing_matching_rules(self):
        for index, value in ((1, 'OTHER_PRIVATE'), (2, 'OTHER_PRIVATE'), (3, 'alias_sla_verificado'), (4, 99)):
            row = list(self.assignments[0])
            row[index] = value
            result = self.compare(assignments=[tuple(row)])
            self.assertFalse(result['conteudo_publicado_compativel_com_sql'])
            self.assertEqual(result['comparacao_vinculos_regionais']['divergencias_por_campo'],
                             {audit.ASSIGNMENT_FIELDS[index]: 1})

    def test_missing_contacts_and_inactive_or_missing_parents_are_not_accepted(self):
        for changes in ({'contacts': []}, {'assignments': []}, {'parents': []},
                        {'parents': [(self.parents[0][0], False)]}):
            self.assertFalse(self.compare(**changes)['conteudo_publicado_compativel_com_sql'])

    def test_orphan_contacts_are_reported_without_exporting_identity(self):
        row = list(self.contacts[0])
        row[0] = 'REG_OTHER_PRIVATE'
        result = self.compare(contacts=[tuple(row)])
        self.assertEqual(result['contatos_sem_vinculo_regional_presente'], 1)
        self.assertNotIn('REG_OTHER_PRIVATE', json.dumps(result))

    def test_historical_assignments_and_contacts_are_counted_not_adopted(self):
        old_assignment = ('REG_OLD', 'OLD_PRIVATE', 'FORTI_PRIVATE', 'alias_sla_verificado', 99, False)
        old_contact = ('REG_OLD', 'diretor', 'PERSON_PRIVATE', 'OLD_PRIVATE@example.test', False)
        result = self.compare(assignments=[*self.assignments, old_assignment], contacts=[*self.contacts, old_contact])
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['contatos_historicos_preservados'], 1)
        self.assertEqual(result['vinculos_regionais_historicos_preservados'], 1)

    def test_missing_name_or_email_remains_unknown_not_invented_or_dropped(self):
        for index in (2, 3):
            original = list(self.snap.catalog.contacts[0])
            original[index] = None
            catalog = replace(self.snap.catalog, contacts=(tuple(original),))
            snapshot = replace(self.snap, catalog=catalog)
            result = self.compare(snapshot=snapshot, contacts=[(*original, True)])
            self.assertTrue(result['comparacao_contatos_por_papel']['conteudo_confere'])
            self.assertEqual(result['nomes_sem_email_no_banco'] + result['emails_sem_nome_no_banco'], 1)

    def test_unrelated_catalog_bytes_are_distinct_from_contact_or_sheet_changes(self):
        source = list(self.source)
        source[2] = '0' * 64
        result = self.compare(source=source)
        self.assertTrue(result['conteudo_publicado_compativel_com_sql'])
        self.assertFalse(result['conteudo_integral_confere'])
        self.assertEqual(result['campos_da_fonte_divergentes'], ['catalogo_regionais_sha256'])
        for index, value in ((0, 'OTHER_PRIVATE'), (1, '0' * 64)):
            changed = list(self.source)
            changed[index] = value
            self.assertFalse(self.compare(source=changed)['conteudo_publicado_compativel_com_sql'])

    def test_marker_pins_typed_contents_and_source_configuration_not_only_counts(self):
        for marker in (None, (self.marker[0], '0' * 64, self.marker[2]), (self.marker[0], self.marker[1], '0' * 64)):
            self.assertFalse(self.compare(marker=marker)['conteudo_integral_confere'])
        with self.assertRaises(ValueError):
            self.compare(marker=(self.marker[0] + timedelta(days=1), *self.marker[1:]))

    def test_invalid_flags_roles_empty_contacts_and_duplicate_keys_are_blocked(self):
        for rows in ([*self.contacts, self.contacts[0]], [(*self.contacts[0][:-1], 1)],
                     [('REG_BAHIA', 'PRIVATE_ROLE', 'PRIVATE', None, True)],
                     [('REG_BAHIA', 'diretor', None, None, True)]):
            with self.assertRaises(ValueError):
                self.compare(contacts=rows)
        row = list(self.assignments[0])
        row[4] = True
        with self.assertRaises(ValueError):
            self.compare(assignments=[tuple(row)])
        with self.assertRaises(ValueError):
            self.compare(parents=self.parents * 2)

    def test_bulk_queries_are_repeatable_read_only_without_commit(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.source, self.marker]
        cursor.fetchall.side_effect = [self.assignments, self.contacts, self.parents]
        self.assertTrue(audit.inspect_rows(connection, self.snap)['conteudo_integral_confere'])
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(queries[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in queries))
        connection.commit.assert_not_called()

    def test_cli_context_guard_sanitized_failures_and_source_bytes_unchanged(self):
        originals = {name: (self.root / name).read_bytes() for name in ('source.xlsx', 'estrutura_regionais.json')}
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'read_current_snapshot') as read, patch.object(audit, 'connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO):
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
            self.assertNotIn('PRIVATE', output.getvalue())
        self.assertEqual(originals, {name: (self.root / name).read_bytes() for name in originals})


if __name__ == '__main__':
    unittest.main()
