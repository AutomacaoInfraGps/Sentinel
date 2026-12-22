"""SLA display reads cannot change recipients, workbook row identity or missing values."""

from copy import deepcopy
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_sla_contacts_reader as audit
from scripts.database.import_sla_contacts import CONTACT_COLUMNS
from services import sla_contacts_reader as reader
from services import operational_postgres
from tests.unit import operational_sla_contacts_postgres_audit_test as fixtures


class SlaContactsReaderTest(unittest.TestCase):
    def setUp(self):
        fixtures.SlaContactsPostgresAuditTest.setUp(self)
        self.config = {'xlsx_path': str(self.root / 'source.xlsx'), 'sheet_name': 'Contacts'}
        self.now = self.snap.captured_at + timedelta(minutes=1)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.root / 'read.json'),
            patch.object(reader, 'ENVIRONMENT_PATH', self.root / 'environment.json'),
            patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=self.now),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        state = tuple(changes.get(name, getattr(self, name)) for name in ('source', 'assignments', 'contacts', 'parents', 'marker'))
        return reader.prepare_snapshot(state, changes.get('config', self.config), changes.get('now', self.now))

    def load(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def record(self):
        row = self.snap.catalog.assignments[0]
        record = dict.fromkeys(CONTACT_COLUMNS, '')
        record.update(NOME_REGIONAL=row[1], NOME_REG_FORTI=row[2], _row_index=row[4] - 2)
        for role, name_column, email_column in reader.ROLES:
            contact = next((item for item in self.snap.catalog.contacts if item[:2] == (row[0], role)), None)
            if contact:
                record[name_column], record[email_column] = contact[2] or '', contact[3] or ''
        return record

    def project(self, records=None, config=None):
        return reader.project_records([self.record()] if records is None else records,
                                      source_config=self.config if config is None else config,
                                      audit_surface='cadastro_contatos')

    def test_disabled_mode_no_sql_no_status_and_preserves_display(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            self.assertEqual(self.project(), [self.record()])
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_strict_flags_and_context_guard_before_config_or_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_text') as read, patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.ContactReadError):
                    reader.fetch_snapshot()
                read.assert_not_called()
                connect.assert_not_called()

    def test_sql_reconstruction_reproduces_source_digest_and_pins_path_and_sheet(self):
        self.assertEqual(self.prepare(), self.snap)
        for config in ({**self.config, 'xlsx_path': str(self.root / 'different.xlsx')},
                       {**self.config, 'sheet_name': 'Other'}, {'xlsx_path': 'relative.xlsx', 'sheet_name': 'Contacts'}):
            with self.assertRaises(ValueError):
                self.prepare(config=config)

    def test_same_counts_and_marker_do_not_hide_name_email_role_or_binding_changes(self):
        for index, value in ((1, 'gerente'), (2, 'OTHER_PRIVATE'), (3, 'OTHER_PRIVATE@example.test')):
            row = list(self.contacts[0])
            row[index] = value
            with self.assertRaises(ValueError):
                self.prepare(contacts=[tuple(row)])
        for index, value in ((1, 'OTHER_PRIVATE'), (2, 'OTHER_PRIVATE'), (4, 99)):
            row = list(self.assignments[0])
            row[index] = value
            with self.assertRaises(ValueError):
                self.prepare(assignments=[tuple(row)])

    def test_missing_marker_freshness_and_future_clock_fail_closed(self):
        for marker in (None, (self.now + timedelta(seconds=1), *self.marker[1:]),
                       (self.marker[0].replace(tzinfo=None), *self.marker[1:]),
                       (self.marker[0], self.marker[1], '0' * 64)):
            with self.assertRaises(ValueError):
                self.prepare(marker=marker)
        with self.assertRaises(ValueError):
            self.prepare(now=self.snap.captured_at + timedelta(seconds=reader.SYNC_TTL_SECONDS + 1))

    def test_historical_contacts_are_not_adopted_and_missing_parents_block(self):
        old = ('REG_OLD', 'diretor', 'OLD_PRIVATE', 'OLD_PRIVATE@example.test', False)
        self.assertEqual(self.prepare(contacts=[*self.contacts, old]), self.snap)
        with self.assertRaises(ValueError):
            self.prepare(parents=[])
        with self.assertRaises(ValueError):
            self.prepare(contacts=[])

    def test_exact_display_projection_keeps_row_index_extra_columns_and_input_unchanged(self):
        self.load()
        records = [{**self.record(), 'extra': 'LOCAL_PRIVATE'}]
        original = deepcopy(records)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.project(records), records)
        fetch.assert_not_called()
        self.assertEqual(records, original)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['cadastro_contatos']['fontes']['postgresql'], 1)

    def test_unknown_roles_keep_empty_and_sem_placeholders_without_inventing_contacts(self):
        self.load()
        record = self.record()
        record['NOME_APOIO_2'], record['EMAIL_APOIO_2'] = 'SEM_NOME', 'SEM_EMAIL'
        self.assertEqual(self.project([record]), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['cadastro_contatos']['fontes']['postgresql'], 1)

    def test_reordered_source_rows_changed_labels_and_duplicate_indices_stay_local(self):
        self.load()
        for field, value in (('_row_index', 99), ('NOME_REGIONAL', 'OTHER_PRIVATE'), ('NOME_REG_FORTI', 'OTHER_PRIVATE')):
            record = dict(self.record(), **{field: value})
            self.assertEqual(self.project([record]), [record])
        records = [self.record(), self.record()]
        self.assertEqual(self.project(records), records)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['cadastro_contatos']['fontes']['postgresql'], 0)

    def test_freshly_edited_contacts_and_new_configuration_are_never_reverted(self):
        self.load()
        record = dict(self.record(), EMAIL_DIRETOR='NEW_PRIVATE@example.test')
        self.assertEqual(self.project([record]), [record])
        self.assertEqual(self.project(config={**self.config, 'xlsx_path': str(self.root / 'new.xlsx')}), [self.record()])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['cadastro_contatos']['fontes']['postgresql'], 0)

    def test_ttl_disable_and_negative_memory_age_preserve_source(self):
        self.load()
        for clock in (99, 111):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertEqual(self.project(), [self.record()])
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertEqual(self.project(), [self.record()])

    def test_fetch_reads_config_and_read_only_sql_not_the_workbook_and_never_activates(self):
        state = (self.source, self.assignments, self.contacts, self.parents, self.marker)
        before = (self.root / 'source.xlsx').read_bytes()
        with patch.object(reader, 'read_rows', return_value=state), patch.object(Path, 'read_bytes') as read, \
                patch.object(operational_postgres, 'connect_collector') as connect:
            self.assertEqual(reader.fetch_snapshot(), self.snap)
            connect.assert_called_once_with(read_only=True)
            read.assert_not_called()
        self.assertIsNone(reader._snapshot)
        self.assertEqual(before, (self.root / 'source.xlsx').read_bytes())

    def test_failure_clears_memory_and_status_never_exports_personal_data_or_paths(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', reader.STATUS_PATH.read_text())
        self.assertNotIn(str(self.root), reader.STATUS_PATH.read_text())

    def test_default_audit_no_sql_explicit_check_no_activation_and_status_whitelist(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.snap) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            self.assertEqual(audit.main(['--check-database']), 0)
            fetch.assert_called_once_with()
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertNotIn(str(self.root), output.getvalue())
        self.assertIsNone(reader._snapshot)
        self.load()
        self.project()
        reader._publish_status('leitura_preparada', None)
        with patch.object(audit, 'datetime') as clock:
            clock.now.return_value = self.now
            clock.fromisoformat.side_effect = datetime.fromisoformat
            self.assertTrue(audit._observed_status()['leitor_preparado'])
            status = json.loads(reader.STATUS_PATH.read_text())
            status['leituras_observadas']['por_superficie']['EMAIL_PRIVATE@example.test'] = {}
            reader.STATUS_PATH.write_text(json.dumps(status))
            with self.assertRaises(ValueError):
                audit._observed_status()

    def test_worker_guard_and_singleton(self):
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            with patch.object(reader, 'allowed_runtime', return_value=False):
                self.assertIsNone(reader.start_reader())
                thread.assert_not_called()
            reader.start_reader()
            self.assertIs(reader.start_reader(), thread.return_value)
            thread.return_value.start.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
