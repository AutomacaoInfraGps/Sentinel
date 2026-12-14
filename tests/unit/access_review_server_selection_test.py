import json
import tempfile
import unittest
from pathlib import Path

from services.access_review_v1.server_selection import normalize_selection, server_choices


class ServerSelectionTest(unittest.TestCase):
    def test_all_none_and_explicit_empty_are_distinct(self):
        self.assertIsNone(normalize_selection(None))
        self.assertEqual(normalize_selection([]), [])
        self.assertEqual(normalize_selection([' SRV01 ', 'srv01', 'srv02.example.invalid']), ['srv01', 'srv02.example.invalid'])

    def test_rejects_commands_urls_ips_and_unbounded_input(self):
        for value in ('srv01', ['http://srv01'], ['srv01;whoami'], ['*'], ['127.0.0.1'], [None], ['srv01']*101):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_selection(value)

    def test_uses_only_sentinel_inventory_and_does_not_expose_unknown_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root/'runtime/inventarios-servidores'
            folder.mkdir(parents=True)
            (folder/'Inventario-Servidores-test.json').write_text(json.dumps({'Servidores': ['srv01.example.invalid', 'srv02.example.invalid', 'invalid/command']}))
            rows = server_choices(root, [{'nome':'SRV01', 'senha':'SECRET'}, {'nome':'linux01','sistema_operacional':'Linux'}, {'nome':'disabled', 'ativo':False}])
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['id'], 'srv01')
            self.assertEqual(rows[0]['sources'], ['Sentinel'])
            self.assertNotIn('SECRET', str(rows))

    def test_saved_selection_reaches_executor(self):
        from unittest.mock import patch
        from tests.unit.access_review_automate_test import AutomateTest
        fixture = AutomateTest()
        fixture.setUp()
        try:
            fixture.job['meta']['windows_servers'] = ['SRV01']
            fixture.store.save(fixture.job)
            from services.access_review_v1.run_automate import execute
            with patch('services.access_review_v1.run_automate.run_access_review', return_value={'success':True,'outcome':'success','message':'OK'}) as runner:
                self.assertEqual(execute(fixture.id, fixture.root), 0)
                self.assertEqual(runner.call_args.kwargs['windows_servers'], ['srv01'])
        finally:
            fixture.doCleanups()

    def test_linux_distributions_in_os_or_legacy_type_are_excluded(self):
        rows = [{'nome':'win01','sistema_operacional':'Windows Server 2022'}, {'nome':'unknown01'}]
        for index, system in enumerate(('Linux', 'ubuntu', 'Debian 12', 'CentOS Stream', 'Red Hat Enterprise Linux', 'Rocky Linux', 'AlmaLinux', 'SUSE Linux Enterprise')):
            for field in ('sistema_operacional', 'tipo'):
                rows.append({'nome':f'linux{index}-{field.replace("_", "-")}', field:system})
        choices = server_choices(None, rows)
        self.assertEqual({row['id'] for row in choices}, {'win01','unknown01'})
