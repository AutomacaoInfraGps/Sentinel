"""Repository contract with transactional SQL model; no devices or production SQL."""

from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from services import vm_repository as module


CODE = 'REG_RIO_DE_JANEIRO'


def catalog(**changes):
    return {'id': 'vm-original', 'name': 'VM test', 'ip': '192.0.2.1',
            'regional': 'Rio de Janeiro', 'description': '', **changes}


class UniqueViolation(RuntimeError):
    sqlstate = '23505'


class MemoryProtector:
    """Opaque tokens, not encryption. The real Windows DPAPI is not mocked as proven."""
    def __init__(self):
        self.values = {}

    def protect(self, value):
        token = uuid4().bytes
        self.values[token] = value
        return token

    def unprotect(self, value):
        return self.values[value]


class Database:
    def __init__(self):
        self.rows, self.declarations, self.access = {}, {}, {}
        self.parents = {CODE: True, 'REG_OTHER': True}
        self.queries = []
        self.commit_failure = False
        self.lock_hook = None
        self.result = None
        self.read_only = False
        self.activation = None

    def __enter__(self):
        self.before = deepcopy((self.rows, self.declarations, self.access))
        return self

    def __exit__(self, kind, value, traceback):
        if kind or self.commit_failure:
            self.rows, self.declarations, self.access = self.before
        if self.commit_failure:
            raise OSError('PRIVATE commit result unknown')
        return False

    @contextmanager
    def cursor(self):
        yield self

    def row(self, vm_id):
        item = self.rows[vm_id]
        fields, origin, ip = self.declarations.get(vm_id, (None, None, None))
        return (vm_id, item['ip'], item['code'], deepcopy(item['catalog']), item['revision'],
                deepcopy(fields), origin, ip, vm_id in self.access)

    def execute(self, sql, params=None):
        self.queries.append((sql, deepcopy(params)))
        if sql.startswith('SET TRANSACTION'):
            self.read_only = 'READ ONLY' in sql
            return
        if sql.startswith('SET '):
            return
        if sql.startswith(('INSERT', 'UPDATE', 'DELETE')) and self.read_only:
            raise AssertionError('Write in read-only transaction')
        if sql.startswith('SELECT current_database()'):
            self.result = ('sentinel', 'sentinel_collector', 5433)
        elif sql.startswith('SELECT version FROM operacional.vm_runtime_ativacao'):
            self.result = self.activation
        elif sql.startswith('SELECT codigo FROM operacional.regionais'):
            self.result = (params[0],) if self.parents.get(params[0]) else None
        elif sql.startswith(module.READ_SQL):
            self.result = (self.row(params[0]) if params[0] in self.rows else None) if params else [self.row(key) for key in sorted(self.rows)]
        elif sql.startswith('SELECT id FROM operacional.vm_runtime_cadastro'):
            if self.lock_hook:
                callback, self.lock_hook = self.lock_hook, None
                callback()
            self.result = (params[0],) if params[0] in self.rows else None
        elif sql.startswith('SELECT mecanismo,credencial'):
            self.result = self.access.get(params[0])
        elif sql.startswith('INSERT INTO operacional.vm_runtime_cadastro'):
            vm_id, ip, code, raw = params
            if vm_id in self.rows or any(row['ip'] == ip for row in self.rows.values()):
                raise UniqueViolation('PRIVATE duplicate IP')
            self.rows[vm_id] = {'ip': ip, 'code': code, 'catalog': json.loads(raw), 'revision': 1}
        elif sql.startswith('INSERT INTO operacional.vm_runtime_acesso'):
            self.access[params[0]] = tuple(params[1:])
        elif sql.startswith('INSERT INTO operacional.vm_runtime_declaracoes'):
            self.declarations[params[0]] = (json.loads(params[1]), params[2], params[3])
        elif sql.startswith('UPDATE operacional.vm_runtime_cadastro SET ip='):
            ip, code, raw, vm_id = params
            if any(key != vm_id and row['ip'] == ip for key, row in self.rows.items()):
                raise UniqueViolation('PRIVATE duplicate IP')
            self.rows[vm_id].update(ip=ip, code=code, catalog=json.loads(raw), revision=self.rows[vm_id]['revision'] + 1)
        elif sql.startswith('UPDATE operacional.vm_runtime_cadastro SET revisao='):
            self.rows[params[0]]['revision'] += 1
        elif sql.startswith('DELETE FROM operacional.vm_runtime_cadastro'):
            self.rows.pop(params[0])
            self.declarations.pop(params[0], None)
            self.access.pop(params[0], None)
        else:
            raise AssertionError('Unexpected repository SQL: ' + sql)

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


class VMRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.factory = MagicMock(return_value=self.db)
        self.protector = MemoryProtector()
        self.repo = module.VMRepository(connection_factory=self.factory, protector=self.protector)
        self.secret = module.VMCredentials('PRIVATE_USER', ' PRIVATE_PASSWORD ')

    def create(self, **kwargs):
        return self.repo.create(catalog(), CODE, **kwargs)

    def test_create_preserves_identity_without_credential_keys_in_metadata_or_queries(self):
        result = self.create(credentials=self.secret)
        self.assertEqual(result.catalog, catalog())
        self.assertEqual(result.revision, 1)
        self.assertTrue(result.credential_available)
        self.assertNotIn('PRIVATE', repr(result) + repr(self.secret) + repr(self.db.queries))
        self.assertEqual(self.repo.credentials(result.catalog['id']), self.secret)

    def test_listing_and_getting_do_not_initialize_dpapi_or_read_secret_blob(self):
        self.create(credentials=self.secret)
        self.db.queries.clear()
        repo = module.VMRepository(connection_factory=self.factory)
        with patch.object(repo, '_codec', side_effect=AssertionError('Decrypt forbidden')):
            self.assertEqual(len(repo.list()), 1)
            self.assertEqual(repo.get('vm-original').catalog, catalog())
        self.assertFalse(any('SELECT mecanismo,credencial' in sql for sql, _ in self.db.queries))
        self.factory.assert_called_with(read_only=True)

    def test_default_ids_use_uuid_and_duplicate_ip_is_atomic(self):
        item = catalog()
        item.pop('id')
        first = self.repo.create(item, CODE)
        self.assertTrue(first.catalog['id'].startswith('vm-'))
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.repo.create(item, CODE)
        self.assertEqual(caught.exception.code, 'conflito')
        self.assertEqual(len(self.db.rows), 1)

    def test_commit_failure_does_not_return_success_or_leave_partial_credentials(self):
        self.db.commit_failure = True
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.create(credentials=self.secret)
        self.assertEqual(caught.exception.code, 'indisponivel')
        self.assertEqual((self.db.rows, self.db.access), ({}, {}))
        self.assertNotIn('PRIVATE', str(caught.exception))

    def test_crypto_failure_prevents_sql_and_never_writes_local_file(self):
        with patch.object(self.protector, 'protect', side_effect=OSError('PRIVATE')):
            with self.assertRaises(module.VMRepositoryError) as caught:
                self.create(credentials=self.secret)
        self.factory.assert_not_called()
        self.assertEqual(caught.exception.code, 'credencial_indisponivel')

    def test_protection_roundtrip_must_match_before_any_sql_write(self):
        with patch.object(self.protector, 'unprotect', return_value='different'):
            with self.assertRaises(module.VMRepositoryError):
                self.create(credentials=self.secret)
        self.factory.assert_not_called()

    def test_explicit_region_binding_and_active_parent_required(self):
        with self.assertRaises(module.VMRepositoryError):
            self.repo.create(catalog(regional='Other label'), 'REG_OTHER')
        self.db.parents[CODE] = False
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.create()
        self.assertEqual(caught.exception.code, 'vinculo_invalido')
        self.assertEqual(self.db.rows, {})

    def test_metadata_whitelist_blocks_plaintext_credentials_and_unknown_fields(self):
        for field in ('username', 'password', 'details', 'status', 'unreviewed'):
            with self.subTest(field=field), self.assertRaises(module.VMRepositoryError):
                self.repo.create(catalog(**{field: 'PRIVATE'}), CODE)
        self.factory.assert_not_called()

    def test_ip_validation_does_not_resolve_dns_or_accept_scoped_addresses(self):
        for ip in ('host.example', 'fe80::1%12', 'bad', '192.0.2.1/24'):
            with self.subTest(ip=ip), self.assertRaises(module.VMRepositoryError):
                self.repo.create(catalog(ip=ip), CODE)
        self.factory.assert_not_called()

    def test_updates_use_revision_and_reject_stale_writers_without_overwriting(self):
        old = self.create()
        current = self.repo.update_catalog(old.catalog['id'], {'name': 'new'}, expected_revision=1)
        self.assertEqual(current.revision, 2)
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.repo.update_catalog(old.catalog['id'], {'description': 'stale'}, expected_revision=1)
        self.assertEqual(caught.exception.code, 'conflito')
        self.assertEqual(self.repo.get(old.catalog['id']).catalog['name'], 'new')

    def test_conflicting_ip_update_rolls_back_without_changing_catalog_or_revision(self):
        self.create()
        self.repo.create(catalog(id='other', ip='192.0.2.2'), CODE)
        with self.assertRaises(module.VMRepositoryError):
            self.repo.update_catalog('vm-original', {'ip': '192.0.2.2'}, expected_revision=1)
        record = self.repo.get('vm-original')
        self.assertEqual(record.catalog['ip'], '192.0.2.1')
        self.assertEqual(record.revision, 1)

    def test_boolean_revision_and_identity_changes_are_not_accepted(self):
        self.create()
        with self.assertRaises(module.VMRepositoryError):
            self.repo.update_catalog('vm-original', {}, expected_revision=True)
        with self.assertRaises(module.VMRepositoryError):
            self.repo.update_catalog('vm-original', {'id': 'other'}, expected_revision=1)

    def test_declarations_preserve_absent_dates_and_declared_not_measured_origin(self):
        self.create()
        result = self.repo.update_declarations('vm-original', {'status': 'Unknown', 'last_check': None},
                                               origin='legado_json', expected_ip='192.0.2.1')
        self.assertEqual(result.native()['status'], 'Unknown')
        self.assertIsNone(result.native()['last_check'])
        self.assertNotIn('coletado_em', result.native())
        self.assertEqual(result.declaration_origin, 'legado_json')
        self.assertEqual(result.revision, 1)

    def test_declaration_merge_reads_fresh_child_after_lock_is_acquired(self):
        self.create()
        self.db.lock_hook = lambda: self.db.declarations.update({'vm-original': ({'memory': 4096}, 'operador', '192.0.2.1')})
        result = self.repo.update_declarations('vm-original', {'status': 'Unknown'},
                                               origin='vm_manager_declarado', expected_ip='192.0.2.1')
        self.assertEqual(result.declarations, {'memory': 4096, 'status': 'Unknown'})
        sql = [query for query, _ in self.db.queries]
        lock_index = next(index for index, query in enumerate(sql) if query.endswith(' FOR UPDATE'))
        self.assertTrue(sql[lock_index + 1].startswith(module.READ_SQL))

    def test_ip_change_hides_previous_target_declarations_and_rejects_late_result(self):
        self.create()
        self.repo.update_declarations('vm-original', {'memory': 4096}, origin='operador', expected_ip='192.0.2.1')
        result = self.repo.update_catalog('vm-original', {'ip': '192.0.2.2'}, expected_revision=1)
        self.assertEqual(result.declarations['memory'], 4096)
        self.assertNotIn('memory', result.native())
        with self.assertRaises(module.VMRepositoryError):
            self.repo.update_declarations('vm-original', {'status': 'Running'},
                                          origin='vm_manager_declarado', expected_ip='192.0.2.1')
        current = self.repo.update_declarations('vm-original', {'status': 'Unknown'},
                                                origin='operador', expected_ip='192.0.2.2')
        self.assertNotIn('memory', current.declarations)

    def test_technical_fields_do_not_allow_secrets_or_claim_confirmed_origin(self):
        self.create()
        for fields, origin in (({'details': {'password': 'PRIVATE'}}, 'operador'),
                               ({'details': {'items': [{'ToKeN': 'PRIVATE'}]}}, 'operador'),
                               ({'memory': -1}, 'operador'), ({'processors': True}, 'operador'),
                               ({'uptime': float('nan')}, 'operador'), ({'status': 'Running'}, 'coleta_confirmada'),
                               ({'last_check': '12:00'}, 'operador')):
            with self.subTest(origin=origin), self.assertRaises(module.VMRepositoryError):
                self.repo.update_declarations('vm-original', fields, origin=origin, expected_ip='192.0.2.1')
        self.assertEqual(self.db.declarations, {})

    def test_credentials_are_bound_to_vm_identity_and_not_transferable_by_row_swap(self):
        self.create(credentials=self.secret)
        self.repo.create(catalog(id='other', ip='192.0.2.2'), CODE)
        self.db.access['other'] = self.db.access['vm-original']
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.repo.credentials('other')
        self.assertEqual(caught.exception.code, 'credencial_indisponivel')

    def test_wrong_windows_profile_missing_or_unreadable_secret_blocks_access_only(self):
        self.create(credentials=self.secret)
        wrong = module.VMRepository(connection_factory=self.factory, protector=MemoryProtector())
        self.assertEqual(len(wrong.list()), 1)
        with self.assertRaises(module.VMRepositoryError):
            wrong.credentials('vm-original')

    def test_credential_rotation_is_versioned_and_preserves_whitespace(self):
        self.create(credentials=self.secret)
        new = module.VMCredentials('OTHER_PRIVATE', '  new password  ')
        result = self.repo.set_credentials('vm-original', new, expected_revision=1)
        self.assertEqual(result.revision, 2)
        self.assertEqual(self.repo.credentials('vm-original'), new)
        with self.assertRaises(module.VMRepositoryError):
            self.repo.set_credentials('vm-original', self.secret, expected_revision=1)
        self.assertEqual(self.repo.credentials('vm-original'), new)

    def test_failed_rotation_commit_keeps_previous_ciphertext_and_revision(self):
        self.create(credentials=self.secret)
        before = deepcopy(self.db.access)
        self.db.commit_failure = True
        with self.assertRaises(module.VMRepositoryError):
            self.repo.set_credentials('vm-original', module.VMCredentials('other', 'new'), expected_revision=1)
        self.assertEqual(self.db.access, before)
        self.assertEqual(self.db.rows['vm-original']['revision'], 1)
        self.db.commit_failure = False
        self.assertEqual(self.repo.credentials('vm-original'), self.secret)

    def test_delete_cascades_and_late_writer_cannot_resurrect_vm(self):
        self.create(credentials=self.secret)
        self.repo.update_declarations('vm-original', {'status': 'Unknown'}, origin='operador', expected_ip='192.0.2.1')
        self.repo.delete('vm-original', expected_revision=1)
        self.assertEqual((self.db.rows, self.db.access, self.db.declarations), ({}, {}, {}))
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.repo.update_declarations('vm-original', {}, origin='operador', expected_ip='192.0.2.1')
        self.assertEqual(caught.exception.code, 'nao_encontrada')

    def test_missing_vm_is_not_silently_an_empty_record(self):
        with self.assertRaises(module.VMRepositoryError) as caught:
            self.repo.get('missing')
        self.assertEqual(caught.exception.code, 'nao_encontrada')

    def test_stale_delete_leaves_catalog_and_secret_untouched(self):
        self.create(credentials=self.secret)
        self.repo.update_catalog('vm-original', {'name': 'new'}, expected_revision=1)
        with self.assertRaises(module.VMRepositoryError):
            self.repo.delete('vm-original', expected_revision=1)
        self.assertTrue(self.repo.get('vm-original').credential_available)

    def test_database_down_returns_no_list_and_never_falls_back(self):
        self.factory.side_effect = OSError('PRIVATE connection values')
        with patch.object(Path, 'read_text', side_effect=AssertionError('No fallback')):
            with self.assertRaises(module.VMRepositoryError) as caught:
                self.repo.list()
        self.assertEqual(caught.exception.code, 'indisponivel')
        self.assertNotIn('PRIVATE', str(caught.exception))

    def test_real_connection_factory_blocks_dev_and_hml_before_connect(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(module.VMRepositoryError):
                    module.VMRepository().list()
                connect.assert_not_called()

    def test_ddl_keeps_credentials_private_and_legacy_tables_untouched(self):
        root = Path(__file__).resolve().parents[2]
        sql = (root / 'scripts/database/sql/036_vm_runtime_repository.sql').read_text()
        self.assertIn('credencial bytea', sql)
        self.assertIn('ON DELETE CASCADE', sql)
        self.assertIn('revisao bigint', sql)
        self.assertNotIn('TO sentinel_api', sql)
        self.assertNotIn('TO sentinel_reader', sql)
        self.assertNotIn('ALTER TABLE', sql)
        self.assertTrue(all('FOR SHARE' not in value for value in module.VMRepository._regional.__code__.co_consts
                            if isinstance(value, str)))


if __name__ == '__main__':
    unittest.main()
