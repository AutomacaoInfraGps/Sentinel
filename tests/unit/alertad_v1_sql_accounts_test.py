from contextlib import closing
from pathlib import Path
import sqlite3
import unittest

from scripts.database import rehearse_alertad_v1_accounts as accounts
from scripts.database import rehearse_alertad_v1_core as previous
from services.alertad_v1.src.alertad.persistence import EventStore
from services.alertad_v1.src.alertad.sentinel_read import SentinelAlertReader
from services.alertad_v1_sql_core import IsolatedV1Core, Row, CoreError
from services.alertad_v1_sql_reader import IsolatedV1Reader
from tools.manual.build_alertad_v1_core_sql import compile_query
import alertad_v1_sql_core_test as transport

DATABASE = 'sentinel_alertad_v1_accounts_20261223_200000_001'


class AccountsTest(unittest.TestCase):
    def setUp(self):
        transport.CoreTest.setUp(self)

    def factory(self, *, read_only):
        return transport.CoreTest.factory(self,read_only=read_only,identity=(DATABASE,'sentinel_collector',5433))

    def test_accounts_reader_and_expiry_in_copy_preserve_core_data(self):
        previous.exercise(DATABASE,self.factory)
        report=accounts.exercise(DATABASE,self.factory)
        self.assertTrue(all(report.values()))
        self.assertTrue(all(connection.closed for connection in self.connections))

    def test_same_business_scenarios_pass_on_original_v1(self):
        path=Path(self.temp.name)/'legacy.db'
        store=EventStore(path)
        peer=EventStore(path)
        report=accounts.scenario(store,peer,SentinelAlertReader(path))
        self.assertTrue(all(report.values()))

    def test_sql_adapts_null_parameters_aggregates_and_ascii_nocase(self):
        sql,_,_=compile_query('SELECT * FROM authentication_events WHERE (? IS NULL OR account_sid=?)')
        self.assertIn('CAST(%s AS text) IS NULL',sql)
        sql,_,_=compile_query('SELECT SUM(after_lockout) FROM authentication_events')
        self.assertIn('CAST(SUM(after_lockout) AS bigint)',sql)
        sql,_,_=compile_query('SELECT a.account_name FROM monitored_accounts a ORDER BY a.account_name COLLATE NOCASE')
        self.assertIn("translate(a.account_name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')",sql)
        sql,_,_=compile_query("SELECT kind FROM account_alerts WHERE kind NOT LIKE 'password_%'")
        self.assertIn("'password_%%'",sql)

    def test_reader_hides_transport_column_and_cannot_use_legacy_store(self):
        row=Row(['source_order','account_sid','value'],[99,'synthetic',7])
        self.assertNotIn('source_order',dict(row))
        self.assertEqual(row[0],'synthetic')
        with self.assertRaises(TypeError): IsolatedV1Reader(object())

    def test_reader_refuses_write_and_closes_failed_transaction(self):
        previous.seed(DATABASE,self.factory)
        reader=IsolatedV1Reader(IsolatedV1Core(DATABASE,connection_factory=self.factory))
        connection=reader._connect()
        try:
            with self.assertRaisesRegex(CoreError,'escrita_em_leitura'):
                connection.execute('UPDATE monitored_accounts SET enabled=0 WHERE enabled=1')
        finally:
            connection.close()
        self.assertTrue(self.connections[-1].closed)
        self.assertTrue(self.connections[-1].read_only)


if __name__=='__main__':
    unittest.main()
