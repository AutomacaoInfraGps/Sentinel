"""Partial publications authorize only exact published SQL identities, never a whole inventory."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import unittest
from unittest.mock import MagicMock, patch

from services import switch_reader as reader
from services import operational_postgres
from services.operational_switch_postgres import prepare_switch_snapshot
from tests.unit.operational_switch_catalog_test import regionals
from tests.unit import switch_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class SwitchIncrementalReaderTest(unittest.TestCase):
    setUp = fixtures.SwitchReaderTest.setUp
    enable = fixtures.SwitchReaderTest.enable
    load = fixtures.SwitchReaderTest.load

    def partial(self):
        return prepare_switch_snapshot({'Switch A': self.record}, regionals(), self.now, False)

    def extra(self, **changes):
        record = dict(self.record, hostid='200', **changes)
        snapshot = prepare_switch_snapshot({'Switch B': record}, regionals(), self.now, True)
        return (*snapshot.rows[0], True)

    def prepare(self, publication, rows):
        return reader.prepare_snapshot(publication, rows, (publication.published_at, publication.digest), self.now)

    def test_partial_accepts_exact_subset_without_adopting_other_sql_rows(self):
        partial = self.partial()
        rows = [*self.rows, self.extra()]
        before = deepcopy(rows)
        self.assertEqual(self.prepare(partial, rows), self.snapshot)
        self.assertEqual(rows, before)
        self.assertNotIn(('zabbix', '200'), self.prepare(partial, rows))

    def test_full_inventory_still_rejects_unexpected_active_sql_rows(self):
        with self.assertRaises(reader.SwitchReadError) as error:
            self.prepare(self.publication, [*self.rows, self.extra()])
        self.assertEqual(error.exception.diagnostic['codigo'], 'conteudo_divergente')

    def test_partial_requires_matching_marker_time_and_digest(self):
        partial = self.partial()
        for marker in (None, self.marker, (self.now - timedelta(seconds=1), partial.digest)):
            with self.subTest(marker=marker), self.assertRaises(reader.SwitchReadError) as error:
                reader.prepare_snapshot(partial, self.rows, marker, self.now)
            self.assertEqual(error.exception.diagnostic['codigo'], 'marcador_divergente')

    def test_partial_rejects_missing_or_historical_published_row(self):
        partial = self.partial()
        for rows in ([self.extra()], [(*partial.rows[0], False), self.extra()]):
            with self.subTest(rows=rows), self.assertRaises(reader.SwitchReadError) as error:
                self.prepare(partial, rows)
            self.assertEqual(error.exception.diagnostic['codigo'], 'conteudo_divergente')

    def test_partial_requires_every_published_field_to_match(self):
        partial = self.partial()
        for index, value in (
            (5, 'REG_OTHER'), (6, 'OTHER'), (9, '192.0.2.99'), (10, 'other-model'),
            (15, 'offline'), (16, partial.rows[0][16] + timedelta(seconds=1)),
            (17, True), (18, '1'), (22, 1),
        ):
            changed = list(self.rows[0])
            changed[index] = value
            with self.subTest(field=index), self.assertRaises(reader.SwitchReadError) as error:
                self.prepare(partial, [tuple(changed), self.extra()])
            self.assertEqual(error.exception.diagnostic['codigo'], 'conteudo_divergente')

    def test_partial_keeps_identity_and_presence_validation(self):
        partial = self.partial()
        for rows in (self.rows * 2, [*self.rows, self.extra(), self.extra()],
                     [(*partial.rows[0], 1)]):
            with self.subTest(rows=rows), self.assertRaises(reader.SwitchReadError) as error:
                self.prepare(partial, rows)
            self.assertEqual(error.exception.diagnostic['codigo'], 'estrutura_invalida')

    def test_partial_rejects_empty_and_future_publications_and_observations(self):
        partial = self.partial()
        for publication, rows, reason in (
            (replace(partial, rows=()), [], 'publicacao_vazia'),
            (replace(partial, published_at=self.now + timedelta(seconds=1)), self.rows, 'publicacao_futura'),
        ):
            with self.subTest(reason=reason), self.assertRaises(reader.SwitchReadError) as error:
                self.prepare(publication, rows)
            self.assertEqual(error.exception.diagnostic['codigo'], reason)
        row = list(partial.rows[0])
        row[16] = self.now + timedelta(seconds=1)
        with self.assertRaises(reader.SwitchReadError) as error:
            self.prepare(replace(partial, rows=(tuple(row),)), [(*row, True)])
        self.assertEqual(error.exception.diagnostic['codigo'], 'observacao_futura')

    def test_duplicate_ip_and_unbound_other_identity_do_not_expand_batch(self):
        partial = self.partial()
        snapshot = self.prepare(partial, [*self.rows, self.extra(regional='UNBOUND')])
        self.assertEqual(list(snapshot), [('zabbix', '100')])

    def test_full_to_partial_to_full_refresh_never_retains_unpublished_sql_rows(self):
        other = dict(self.record, hostid='200')
        full = prepare_switch_snapshot({'Switch A': self.record, 'Switch B': other}, regionals(), self.now, True)
        full_snapshot = self.prepare(full, [(*row, True) for row in full.rows])
        partial_snapshot = self.prepare(self.partial(), [*self.rows, self.extra()])
        self.enable()
        for snapshot, expected in ((full_snapshot, 2), (partial_snapshot, 1), (full_snapshot, 2)):
            with patch.object(reader, 'fetch_snapshot', return_value=snapshot):
                self.assertTrue(reader.refresh())
            self.assertEqual(len(reader._snapshot), expected)
            self.assertEqual(reader.lookup(other) is not None, expected == 2)

    def test_partial_cold_start_projects_only_published_rows_and_preserves_protection(self):
        self.snapshot = self.prepare(self.partial(), [*self.rows, self.extra()])
        self.load()
        records = [self.record, dict(self.record, hostid='200'),
                   dict(self.record, status='maintenance', em_manutencao=True)]
        before = deepcopy(records)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = reader.project_records(records, audit_surface='detalhe_regional')
        fetch.assert_not_called()
        self.assertEqual(result, before)
        self.assertEqual(records, before)
        observed = reader.read_audit_snapshot()['por_superficie']['detalhe_regional']
        self.assertEqual(observed['fontes'], {'postgresql': 1, 'cache_local': 2})
        self.assertEqual(observed['status_protegido_preservado'], 1)

    def test_partial_preserves_newer_local_and_same_time_conflict(self):
        self.snapshot = self.prepare(self.partial(), self.rows)
        self.load()
        for record in (dict(self.record, ultima_verificacao=self.now.isoformat()),
                       dict(self.record, status='offline')):
            self.assertEqual(reader.project(record), record)
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 0, 'cache_local': 2})

    def test_partial_fetch_retains_read_only_sql_contract(self):
        partial = self.partial()
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (self.now, partial.digest)
        cursor.fetchall.return_value = [*self.rows, self.extra()]
        with patch.object(reader, 'load_switch_publication', return_value=partial), \
                patch.object(operational_postgres, 'connect_collector') as connect, \
                patch.object(operational_postgres, '_identity'):
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.snapshot)
        connect.assert_called_once_with(read_only=True)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(statements[0].endswith('REPEATABLE READ, READ ONLY'))
        self.assertTrue(all(sql.startswith(('SELECT', 'SET')) for sql in statements))

    def test_regional_partial_batch_does_not_remove_unpublished_local_switches(self):
        self.snapshot = self.prepare(self.partial(), [*self.rows, self.extra()])
        self.load()
        records = [self.record, dict(self.record, hostid='200')]
        namespace = {
            'switch_reader': reader,
            '_formatar_ultima_verificacao_switch': lambda value: value,
        }
        helper = load_function('_obter_switches_detalhe_regional', namespace)
        _, projected = helper('REG_TLSV_POA', {}, {'REG_TLSV_POA': records}, True,
                              audit_surface='detalhe_regional')
        self.assertEqual([record['hostid'] for record in projected], ['100', '200'])
        observed = reader.read_audit_snapshot()['por_superficie']['detalhe_regional']
        self.assertEqual(observed['fontes'], {'postgresql': 1, 'cache_local': 1})


if __name__ == '__main__':
    unittest.main()
