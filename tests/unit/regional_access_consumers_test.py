from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from services import regional_access_storage as storage
from services import regional_access_repository as repository
from tests.unit.regional_access_repository_test import Model, sample

ROOT = Path(__file__).resolve().parents[2]


def load_consumers(root):
    spec = importlib.util.spec_from_file_location('_regional_access_sql_consumers', ROOT/'regional_access.py')
    access = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=root)}):
        spec.loader.exec_module(access)
    return access


class RegionalAccessConsumersTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.access = load_consumers(self.root)
        self.model = Model()
        payload = sample()
        payload['mappings'] = {'mappings': {}, 'excluded': {}}
        payload['discovered'] = {'groups': {}}
        payload['audit'] = {'events': []}
        self.model.row = (1, 1, payload)
        self.repo = repository.RegionalAccessRepository(connection_factory=self.model.connection)
        for key, value in (('ROOT', self.root), ('enabled', Mock(return_value=True)),
                           ('RegionalAccessRepository', Mock(return_value=self.repo))):
            context = patch.object(storage, key, value)
            context.start(); self.addCleanup(context.stop)

    def change(self, action, **kwargs):
        return self.access.change_group_mapping(action, 'GGS_SUPORTE_PRIVATE',
            actor='SYNTHETIC_ACTOR', actor_display='SYNTHETIC_DISPLAY', source_ip='SYNTHETIC_IP', **kwargs)

    def assert_no_local_files(self):
        self.assertEqual(list(self.root.iterdir()), [])

    def test_sql_base_is_used_without_local_static_fallback(self):
        self.access.GROUP_REGIONALS = {'GGS_SUPORTE_PRIVATE': {'REG_UNAUTHORIZED'}}
        result = self.access.access_scope(['GGS_SUPORTE_PRIVATE'], ['REG_PRIVATE','REG_OTHER','REG_UNAUTHORIZED'])
        self.assertEqual(result['allowed'], {'REG_PRIVATE', 'REG_OTHER'})
        self.assertEqual(self.model.reads, [True])
        self.assert_no_local_files()

    def test_additional_binding_keeps_legacy_precedence_over_exclusion(self):
        self.model.row[2]['mappings'] = {
            'mappings': {'GGS_SUPORTE_PRIVATE': ['REG_PRIVATE']},
            'excluded': {'GGS_SUPORTE_PRIVATE': ['REG_PRIVATE', 'REG_OTHER']}}
        self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_PRIVATE'})
        rows = self.access.group_mapping_inventory()
        self.assertTrue(next(row for row in rows if row['regional']=='REG_PRIVATE')['active'])
        self.assertFalse(next(row for row in rows if row['regional']=='REG_OTHER')['active'])

    def test_missing_actor_aborts_without_creating_audit_or_mapping(self):
        before = deepcopy(self.model.row)
        with self.assertRaises(ValueError):
            self.access.change_group_mapping('add', 'GGS_SUPORTE_PRIVATE', actor='', regional='REG_NEW')
        self.assertEqual(self.model.row, before)
        self.assertIsNone(storage._current.get())

    def test_delete_restore_and_audit_each_use_one_revision(self):
        self.change('delete', old_regional='REG_PRIVATE')
        self.assertEqual(self.model.row[1], 2)
        self.assertEqual(self.model.row[2]['mappings']['excluded'], {'GGS_SUPORTE_PRIVATE': ['REG_PRIVATE']})
        self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_OTHER'})
        self.change('restore', old_regional='REG_PRIVATE')
        self.assertEqual(self.model.row[1], 3)
        events = self.model.row[2]['audit']['events']
        self.assertEqual([event['action'] for event in events], ['delete', 'restore'])
        self.assertTrue(all(event['actor']=='SYNTHETIC_ACTOR' for event in events))
        self.assertEqual([event['action'] for event in self.access.mapping_audit_log()], ['restore', 'delete'])
        self.assert_no_local_files()

    def test_update_mapping_discovery_and_audit_commit_together(self):
        self.change('update', old_regional='REG_PRIVATE', regional='REG_NEW')
        self.assertEqual(self.model.row[1], 2)
        self.assertEqual(self.access.access_scope(['GGS_SUPORTE_PRIVATE'])['allowed'], {'REG_OTHER','REG_NEW'})
        saved = self.model.row[2]
        self.assertEqual(saved['discovered']['groups']['GGS_SUPORTE_PRIVATE']['status'], 'approved')
        self.assertEqual(saved['audit']['events'][0]['new_regional'], 'REG_NEW')
        self.assertEqual(len([q for q in self.model.statements if q.startswith('UPDATE')]), 1)
        self.assert_no_local_files()

    def test_failure_during_audit_discards_entire_staged_mapping(self):
        before = deepcopy(self.model.row)
        with patch.object(self.access, 'record_mapping_audit', side_effect=RuntimeError('SYNTHETIC_FAILURE')):
            with self.assertRaises(RuntimeError): self.change('delete', old_regional='REG_PRIVATE')
        self.assertEqual(self.model.row, before)
        self.assertIsNone(storage._current.get())
        self.assert_no_local_files()

    def test_sql_commit_failure_never_succeeds_or_writes_json(self):
        before = deepcopy(self.model.row)
        original = self.repo.save
        def fail(*args, **kwargs):
            self.model.fail_commit = True
            return original(*args, **kwargs)
        with patch.object(self.repo, 'save', side_effect=fail):
            with self.assertRaises(repository.RegionalAccessError): self.change('add', regional='REG_NEW')
        self.assertEqual(self.model.row, before)
        self.assertIsNone(storage._current.get())
        self.assert_no_local_files()

    def test_stale_revision_preserves_concurrent_change(self):
        original = self.repo.save
        def concurrent(payload, **kwargs):
            other = deepcopy(self.model.row[2])
            other['audit']['events'] = [sample()['audit']['events'][0]]
            self.model.row = (1, self.model.row[1]+1, other)
            return original(payload, **kwargs)
        with patch.object(self.repo, 'save', side_effect=concurrent):
            with self.assertRaises(repository.RegionalAccessError) as error:
                self.change('delete', old_regional='REG_PRIVATE')
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.model.row[2]['mappings']['excluded'], {})
        self.assertEqual(self.model.row[2]['audit']['events'], sample()['audit']['events'])

    def test_unaudited_administrative_writes_are_blocked(self):
        operations = (lambda: self.access.approve_group_mapping('GGS_SUPORTE_PRIVATE','REG_NEW'),
                      lambda: self.access.remove_group_mapping('GGS_SUPORTE_PRIVATE','REG_PRIVATE'),
                      lambda: self.access.record_mapping_audit('add','GGS_SUPORTE_PRIVATE','actor'))
        for operation in operations:
            with self.assertRaises(repository.RegionalAccessError): operation()
        self.assertEqual(self.model.reads, [])
        self.assert_no_local_files()

    def test_discovery_does_not_approve_or_grant_access(self):
        self.assertEqual(self.access.observe_support_groups(['GGS_SUPORTE_UNASSIGNED']), ['GGS_SUPORTE_UNASSIGNED'])
        self.assertEqual(self.model.row[2]['discovered']['groups']['GGS_SUPORTE_UNASSIGNED']['status'], 'pending')
        self.assertEqual(self.access.access_scope(['GGS_SUPORTE_UNASSIGNED'])['allowed'], set())
        self.assertEqual(len(self.access.pending_group_suggestions(['REG_A'])), 1)
        self.assertEqual(self.model.row[2]['audit']['events'], [])
        self.assert_no_local_files()

    def test_sql_failure_blocks_even_full_view_and_never_reads_json(self):
        self.model.identity = ('WRONG', 'sentinel_collector', 5433)
        for groups in (['GGS_SUPORTE_PRIVATE'], ['DOMAIN ADMINS'], ['GGS_SUPORTE_CORPORATIVO']):
            with patch.object(Path, 'read_text', side_effect=AssertionError('Local fallback')):
                with self.assertRaises(repository.RegionalAccessError):
                    self.access.access_scope(groups, ['REG_PRIVATE'])

    def test_local_path_override_is_refused_when_sql_selected(self):
        with self.assertRaises(repository.RegionalAccessError):
            self.access.dynamic_group_mapping(self.root/'alternate.json')
        self.assert_no_local_files()

    def test_read_context_cannot_be_upgraded_to_write(self):
        with storage.operation():
            with self.assertRaises(repository.RegionalAccessError):
                self.change('delete', old_regional='REG_PRIVATE')
        self.assertEqual(self.model.row[1], 1)

    def test_snapshot_context_is_not_shared_with_another_thread(self):
        with storage.operation():
            self.assertIsNotNone(storage._current.get())
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertIsNone(pool.submit(storage._current.get).result())
        self.assertIsNone(storage._current.get())

    def test_retention_preserves_last_thousand_events(self):
        payload = self.model.row[2]
        payload['audit']['events'] = [deepcopy(sample()['audit']['events'][0]) for _ in range(1000)]
        self.change('add', regional='REG_NEW')
        self.assertEqual(len(self.model.row[2]['audit']['events']), 1000)
        self.assertEqual(self.model.row[2]['audit']['events'][-1]['action'], 'add')


if __name__ == '__main__':
    unittest.main()
