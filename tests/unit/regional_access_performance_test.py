from copy import deepcopy
import unittest

from flask import Flask, g

from services import regional_access_storage as storage
from services.regional_access_repository import RegionalAccessError
from tests.unit import regional_access_consumers_test as fixtures


class RegionalAccessPerformanceTest(unittest.TestCase):
    setUp = fixtures.RegionalAccessConsumersTest.setUp
    change = fixtures.RegionalAccessConsumersTest.change

    def test_76_record_checks_use_one_sql_snapshot_per_http_request(self):
        app = Flask(__name__)
        with app.test_request_context('/api/notifications'):
            for _ in range(76):
                self.assertTrue(self.access.can_access_regional(['GGS_SUPORTE_PRIVATE'], 'REG_PRIVATE'))
            self.assertEqual(self.model.reads, [True])
            self.assertIn('regional_access_sql', g.response_stage_ms)

    def test_next_request_sees_revocation_even_in_shared_app_context(self):
        app = Flask(__name__)
        with app.app_context():
            with app.test_request_context('/regionais'):
                self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_PRIVATE','REG_OTHER'})
            payload = deepcopy(self.model.row[2])
            payload['base']['GGS_SUPORTE_PRIVATE'] = ['REG_OTHER']
            self.model.row = (1, 2, payload)
            with app.test_request_context('/regionais'):
                self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_OTHER'})
        self.assertEqual(self.model.reads, [True, True])

    def test_edit_reads_fresh_sql_and_invalidates_prior_request_snapshot(self):
        app = Flask(__name__)
        with app.test_request_context('/permissoes-regionais', method='POST'):
            self.access.access_scope(['GGS_SUPORTE_PRIVATE'])
            cached = deepcopy(storage._http_cache()['snapshot'].payload)
            self.change('delete', old_regional='REG_PRIVATE')
            self.assertIsNone(storage._http_cache()['snapshot'])
            self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_OTHER'})
            self.assertEqual(cached['mappings']['excluded'], {})
        self.assertEqual(self.model.reads, [True, True, False, True])

    def test_write_read_failure_discards_cached_grants(self):
        app = Flask(__name__)
        with app.test_request_context('/permissoes-regionais', method='POST'):
            self.access.access_scope(['GGS_SUPORTE_PRIVATE'])
            self.model.fail_commit = True
            with self.assertRaises(RegionalAccessError): self.change('delete', old_regional='REG_PRIVATE')
            self.assertIsNone(storage._http_cache()['snapshot'])
            self.model.fail_commit = False
            payload = deepcopy(self.model.row[2])
            payload['base']['GGS_SUPORTE_PRIVATE'] = ['REG_OTHER']
            self.model.row = (1, 2, payload)
            self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_OTHER'})

    def test_sql_failure_in_next_request_never_uses_previous_snapshot(self):
        app = Flask(__name__)
        with app.app_context():
            with app.test_request_context('/regionais'):
                self.access.access_scope(['GGS_SUPORTE_PRIVATE'])
            self.model.identity = ('WRONG', 'sentinel_collector', 5433)
            with app.test_request_context('/api/notifications'), self.assertRaises(RegionalAccessError):
                self.access.access_scope(['DOMAIN ADMINS'])

    def test_cli_operations_do_not_cache_between_calls(self):
        self.access.access_scope(['GGS_SUPORTE_PRIVATE'])
        self.access.access_scope(['GGS_SUPORTE_PRIVATE'])
        self.assertEqual(self.model.reads, [True, True])


if __name__ == '__main__':
    unittest.main()
