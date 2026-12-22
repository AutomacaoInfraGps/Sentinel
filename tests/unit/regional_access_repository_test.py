from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from services import regional_access_repository as repository


def sample():
    return {'base': {'GGS_SUPORTE_PRIVATE': ['REG_PRIVATE', 'REG_OTHER']},
            'mappings': {'mappings': {'GGS_SUPORTE_PRIVATE': ['REG_PRIVATE']},
                         'excluded': {'GGS_SUPORTE_PRIVATE': ['REG_PRIVATE']},
                         'updated_at': '2026-12-21T09:00:00'},
            'discovered': {'groups': {'GGS_SUPORTE_PRIVATE': {'status': 'approved',
                'approved_regional': 'REG_PRIVATE', 'approved_at': '2026-12-21T09:00:00'}}},
            'audit': {'events': [{'action': 'update', 'actor': 'PRIVATE_ACTOR',
                'actor_display': 'PRIVATE_DISPLAY', 'source_ip': 'PRIVATE_IP',
                'timestamp': '2026-12-21T09:00:00-03:00', 'group': 'GGS_SUPORTE_PRIVATE',
                'old_regional': 'REG_OTHER', 'new_regional': 'REG_PRIVATE'}]}}


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.statements = []
        self.reads = []
        self.fail_commit = False
        self.corrupt_return = False
        self.identity = ('sentinel', 'sentinel_collector', 5433)

    @contextmanager
    def connection(self, *, read_only):
        self.reads.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_ERROR')
        self.row = cursor.row


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only = model, read_only
        self.row, self.result = deepcopy(model.row), None

    def __enter__(self): return self
    def __exit__(self, *args): return False
    def cursor(self): return self
    def fetchone(self): return deepcopy(self.result)

    def execute(self, query, params=None):
        self.model.statements.append(query)
        if query.startswith('SET '): return
        if query.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if query == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if self.read_only:
            raise AssertionError('Write on readonly boundary')
        if query.startswith('INSERT '):
            if self.row is not None: raise Duplicate('PRIVATE_DUPLICATE')
            self.row = (1, 1, json.loads(params[0]))
        elif query.startswith('UPDATE '):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1]+1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = deepcopy(self.row)
        if self.model.corrupt_return:
            self.result = (1, self.row[1], sample())


class RegionalAccessRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.RegionalAccessRepository(connection_factory=self.db.connection)

    def test_full_roundtrip_preserves_lists_dates_authors_and_source_distinctions(self):
        payload = sample()
        payload['mappings']['mappings']['GGS_SUPORTE_PRIVATE'] += ['REG_PRIVATE']
        self.assertEqual(self.repo.initialize(payload).payload, payload)
        self.assertEqual(self.repo.read().payload, payload)
        self.assertEqual(self.db.reads, [False, True])
        payload['audit']['events'].append(deepcopy(payload['audit']['events'][0]))
        saved = self.repo.save(payload, expected_revision=1)
        self.assertEqual(saved.revision, 2)
        self.assertEqual(saved.payload, payload)
        saved.payload['audit']['events'].clear()
        self.assertEqual(len(self.repo.read().payload['audit']['events']), 2)
        self.assertTrue(all('PRIVATE' not in sql for sql in self.db.statements))

    def test_stale_revision_and_duplicate_initialization_leave_original_untouched(self):
        self.repo.initialize(sample())
        original = deepcopy(self.db.row)
        for operation in (lambda: self.repo.initialize(sample()),
                          lambda: self.repo.save(sample(), expected_revision=2)):
            with self.assertRaises(repository.RegionalAccessError) as caught:
                operation()
            self.assertEqual(caught.exception.code, 'conflito')
            self.assertEqual(self.db.row, original)
            self.assertNotIn('PRIVATE', str(caught.exception))

    def test_source_change_or_failed_commit_rolls_back_all_sources(self):
        with self.assertRaises(repository.RegionalAccessError):
            self.repo.initialize(sample(), verify_source=lambda: False)
        self.assertIsNone(self.db.row)
        self.repo.initialize(sample())
        original = deepcopy(self.db.row)
        changed = sample()
        changed['mappings']['excluded'] = {}
        self.db.fail_commit = True
        with self.assertRaises(repository.RegionalAccessError) as caught:
            self.repo.save(changed, expected_revision=1)
        self.assertEqual(caught.exception.code, 'indisponivel')
        self.assertEqual(self.db.row, original)

    def test_wrong_identity_or_uninitialized_state_never_returns_empty_access(self):
        with self.assertRaises(repository.RegionalAccessError) as caught:
            self.repo.read()
        self.assertEqual(caught.exception.code, 'nao_inicializado')
        self.db.identity = ('other', 'sentinel_admin', 5432)
        with self.assertRaises(repository.RegionalAccessError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)

    def test_invalid_structure_unknown_fields_and_revision_fail_before_sql(self):
        variants = [None, {}, dict(sample(), PRIVATE_FIELD='PRIVATE')]
        for field in ('mappings', 'discovered', 'audit'):
            value = sample(); value[field]['password'] = 'PRIVATE'; variants.append(value)
        value = sample(); value['base'] = {}; variants.append(value)
        value = sample(); value['mappings']['excluded'] = None; variants.append(value)
        value = sample(); value['audit']['events'][0]['actor'] = {'PRIVATE': True}; variants.append(value)
        value = sample(); value['audit']['events'][0]['timestamp'] = 'PRIVATE\x00'; variants.append(value)
        value = sample(); value['audit']['events'][0]['actor'] = '\ud800'; variants.append(value)
        for value in variants:
            with self.subTest(value=value), self.assertRaises(repository.RegionalAccessError):
                self.repo.initialize(value)
        for number in (True, 0, -1, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.RegionalAccessError):
                self.repo.save(sample(), expected_revision=number)
        self.assertEqual(self.db.statements, [])

    def test_public_digest_omits_actor_metadata_without_omitting_it_from_storage(self):
        first = sample(); other = sample()
        other['audit']['events'][0].update(actor='ANOTHER', actor_display='ANOTHER', source_ip='ANOTHER')
        self.assertEqual(repository.public_digest(first), repository.public_digest(other))
        other['audit']['events'][0]['action'] = 'delete'
        self.assertNotEqual(repository.public_digest(first), repository.public_digest(other))
        self.assertEqual(repository.validate(first)['audit']['events'][0]['actor'], 'PRIVATE_ACTOR')

    def test_wrong_runtime_stops_before_any_real_connection(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch('services.operational_postgres.connect_collector') as connect:
            with self.assertRaises(repository.RegionalAccessError): repository.connection()
        connect.assert_not_called()

    def test_divergent_returned_payload_aborts_the_transaction(self):
        self.repo.initialize(sample())
        original = deepcopy(self.db.row)
        changed = sample(); changed['mappings']['excluded'] = {}
        self.db.corrupt_return = True
        with self.assertRaises(repository.RegionalAccessError) as caught:
            self.repo.save(changed, expected_revision=1)
        self.assertEqual(caught.exception.code, 'conflito')
        self.assertEqual(self.db.row, original)

    def test_current_precedence_is_preserved_without_importing_web_or_querying_ad(self):
        import ast
        import re
        import unicodedata
        path = Path(__file__).resolve().parents[2]/'regional_access.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        wanted = {'normalize_group_name', 'normalize_regional_code', 'dynamic_group_mapping',
                  'excluded_group_mapping', 'normalized_group_mapping'}
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
        # Exercise just the legacy normalization/precedence; SQL scopes are
        # covered through the actual consumer module in separate tests.
        for node in functions:
            node.decorator_list = []
        payload = sample()
        payload['mappings']['excluded']['GGS_SUPORTE_PRIVATE'].append('REG_OTHER')
        def effective(value):
            namespace = {'re': re, 'unicodedata': unicodedata, '_base_group_mapping': lambda: value['base'],
                         'DYNAMIC_MAPPINGS_FILE': 'unused', '_load_json': lambda path: value['mappings']}
            exec(compile(ast.Module(body=functions, type_ignores=[]), '<legacy-pure-rules>', 'exec'), namespace)
            return namespace['normalized_group_mapping']()
        expected = effective(payload)
        saved = self.repo.initialize(payload)
        self.assertEqual(effective(saved.payload), expected)
        self.assertEqual(expected, {'GGS_SUPORTE_PRIVATE': {'REG_PRIVATE'}})

    def test_schema_has_no_seed_activation_or_public_access(self):
        sql = (Path(__file__).resolve().parents[2]/'scripts/database/sql/053_regional_access_repository.sql').read_text()
        self.assertIn('sentinel_regional_access_rehearsal_', sql)
        self.assertIn('inet_server_port() IS DISTINCT FROM 5433', sql)
        self.assertIn('REVOKE ALL', sql)
        self.assertNotIn('INSERT INTO', sql)
        self.assertNotIn('GRANT ALL', sql)


if __name__ == '__main__':
    unittest.main()
