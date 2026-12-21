from contextlib import redirect_stdout
import importlib.util
import io
import json
from dataclasses import dataclass
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.runtime import write_health
from tests.test_capture_journal import NOW
from tests.test_isolation import LogFactory


@dataclass(frozen=True)
class IntegratedLogFactory:
    def __call__(self):
        from alertad_v2.simulated import SimulatedLog
        from tests.test_detection import auth
        return SimulatedLog(auth(str(i),account='S-1-5-21-1-2-3-10') for i in range(3))


def runner():
    path = Path(__file__).resolve().parents[1] / 'scripts/run_hml.py'
    spec = importlib.util.spec_from_file_location('alertad_v2_hml_test_runner', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HmlRunnerTests(unittest.TestCase):
    def test_continuous_runner_survives_duration_and_exits_on_interrupt(self):
        from types import SimpleNamespace
        module=runner()
        ticks=[0.0]
        sleeps=[]
        def sleep(seconds):
            sleeps.append(seconds)
            ticks[0]+=600
            if len(sleeps)==3:
                raise KeyboardInterrupt()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            scope=root/'scope.json'
            scope.write_text(json.dumps({'assinatura':'AlertAD-Autenticacoes','dominioDns':'example.test',
                'contas':[{'SID':'S-1-5-21-1-2-3-10','SamAccountName':'service-a','Enabled':True}]}))
            with patch.object(module,'state_directory',return_value=root), \
                    patch.object(module,'WindowsLogFactory',return_value=LogFactory()), \
                    patch.object(module,'time',SimpleNamespace(monotonic=lambda:ticks[0],sleep=sleep)), \
                    patch('sys.argv',['run_hml.py','--continuous','--duration','1','--scope',str(scope)]),redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(),130)
            self.assertEqual(len(sleeps),3)
            self.assertTrue(all(seconds==1 for seconds in sleeps))

    def test_continuous_rejects_completion_mode(self):
        module=runner()
        with patch('sys.argv',['run_hml.py','--continuous','--until-recovered','--recover-history']), \
                patch.object(module,'WindowsLogFactory') as source:
            with self.assertRaises(SystemExit) as error:
                module.main()
            self.assertEqual(error.exception.code,2)
            source.assert_not_called()

    def test_finite_runner_uses_only_temporary_state_and_simulated_source(self):
        module = runner()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scope = root / 'scope.json'
            scope.write_text(json.dumps({'assinatura': 'AlertAD-Autenticacoes', 'dominioDns': 'example.test',
                'contas': [{'SID': 'S-1-5-21-1-2-3-10', 'SamAccountName': 'service-a', 'Enabled': True}]}))
            with patch.object(module, 'state_directory', return_value=root), \
                    patch.object(module, 'WindowsLogFactory', return_value=LogFactory()), \
                    patch('sys.argv', ['run_hml.py', '--duration', '1', '--scope', str(scope)]), redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 0)
            health = json.loads((root / 'health.json').read_text())
            self.assertEqual(health['status'], 'stopped')
            self.assertFalse(health['recovery_enabled'])
            self.assertEqual(health['external_messages'], 0)
            self.assertTrue((root / 'capture.db').is_file())
            self.assertTrue((root / 'effects.db').is_file())

    def test_health_command_does_not_initialize_database_or_native_reader(self):
        module = runner()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_health(root / 'health.json', {'heartbeat_utc': NOW.isoformat(), 'status': 'stopped'})
            with patch.object(module, 'STATE', root), patch.object(module, 'utcnow', return_value=NOW), \
                    patch.object(module, 'WindowsLogFactory') as factory, \
                    patch.object(module, 'state_directory') as directory, \
                    patch('sys.argv', ['run_hml.py', '--health']), redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 0)
            self.assertEqual(factory.call_count, 0)
            self.assertEqual(directory.call_count, 0)
            self.assertEqual(len(list(root.iterdir())), 1)

    def test_summary_does_not_start_reader_or_reload_inventory(self):
        from alertad_v2.detection import EffectStore
        from tests.test_detection import auth, pending
        module = runner()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with EffectStore(root / 'effects.db') as store:
                store.apply(pending(auth('one')), now=NOW)
            write_health(root / 'health.json', {'heartbeat_utc': NOW.isoformat(), 'status': 'stopped'})
            with patch.object(module, 'STATE', root), patch.object(module, 'utcnow', return_value=NOW), \
                    patch.object(module, 'WindowsLogFactory') as factory, \
                    patch.object(module, 'load_scope') as inventory, \
                    patch('sys.argv', ['run_hml.py', '--summary']), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(module.main(), 0)
            self.assertEqual(factory.call_count, 0)
            self.assertEqual(inventory.call_count, 0)
            self.assertEqual(json.loads(output.getvalue())['processed']['applied'], 1)

    def test_directory_pilot_is_explicit_and_ends_with_independent_health(self):
        from alertad_v2.directory_service import DirectoryService
        from tests.test_directory_service import FakeReader
        module = runner()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scope = root/'scope.json'
            scope.write_text(json.dumps({'assinatura': 'AlertAD-Autenticacoes', 'dominioDns': 'example.test',
                'contas': [{'SID':'S-1-5-21-1-2-3-10','SamAccountName':'service-a','Enabled':True}]}))
            factory = lambda root, accounts: DirectoryService(root, accounts, reader=FakeReader(), clock=lambda: NOW, poll_seconds=0.02)
            with patch.object(module, 'state_directory', return_value=root), \
                    patch.object(module, 'WindowsLogFactory', return_value=LogFactory()), \
                    patch.object(module, 'DirectoryService', side_effect=factory), \
                    patch.object(module, 'utcnow', return_value=NOW), \
                    patch('sys.argv', ['run_hml.py','--duration','1','--scope',str(scope),'--directory-accounts','1']), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(), 0)
            health = json.loads((root/'health.json').read_text())
            self.assertEqual(health['directory']['status'], 'stopped')
            self.assertEqual(health['directory']['password_queries'], 1)
            self.assertEqual(health['directory']['query_failures'], 0)
            self.assertEqual(health['directory']['external_messages'], 0)

    def test_backup_command_does_not_start_reader_or_load_scope(self):
        module = runner()
        with patch.object(module, 'backup_state', return_value={'status':'OK'}) as backup, \
                patch.object(module, 'WindowsLogFactory') as source, patch.object(module, 'load_scope') as scope, \
                patch('sys.argv', ['run_hml.py','--backup']), redirect_stdout(io.StringIO()):
            self.assertEqual(module.main(), 0)
        self.assertEqual(backup.call_count, 1)
        self.assertEqual(source.call_count, 0)
        self.assertEqual(scope.call_count, 0)

    def test_recovery_summary_reads_only_metadata_without_starting_reader(self):
        module = runner()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_health(root/'health.json', {'heartbeat_utc':NOW.isoformat(),'status':'stopped'})
            with patch.object(module,'STATE',root), patch.object(module,'utcnow',return_value=NOW), \
                    patch.object(module,'summarize_recovery',return_value={'status':'OK'}) as summary, \
                    patch.object(module,'WindowsLogFactory') as source, patch.object(module,'load_scope') as scope, \
                    patch('sys.argv',['run_hml.py','--recovery-summary']), redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(),0)
            self.assertEqual(summary.call_count,1)
            self.assertEqual(source.call_count,0)
            self.assertEqual(scope.call_count,0)

    def test_until_recovered_stops_after_drain_and_settling_before_duration_limit(self):
        from types import SimpleNamespace
        module = runner()
        ticks = [0.0]
        def sleep(seconds):
            ticks[0] += seconds
        fake_time = SimpleNamespace(monotonic=lambda: ticks[0], sleep=sleep)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scope = root/'scope.json'
            scope.write_text(json.dumps({'assinatura':'AlertAD-Autenticacoes','dominioDns':'example.test',
                'contas':[{'SID':'S-1-5-21-1-2-3-10','SamAccountName':'service-a','Enabled':True}]}))
            with patch.object(module,'state_directory',return_value=root), \
                    patch.object(module,'WindowsLogFactory',return_value=LogFactory()), \
                    patch.object(module,'utcnow',return_value=NOW), patch.object(module,'time',fake_time), \
                    patch('sys.argv',['run_hml.py','--duration','100','--scope',str(scope),
                                      '--recover-history','--until-recovered','--settle-seconds','2']), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(),0)
            health = json.loads((root/'health.json').read_text())
            self.assertEqual(health['stop_reason'],'retained_recovery_drained')
            self.assertEqual(health['coverage']['recovering_ranges'],0)
            self.assertLess(ticks[0],100)

    def test_integrated_profile_connects_capture_ad_mailbox_and_publication_in_fresh_state(self):
        from alertad_v2.directory_service import DirectoryService
        from alertad_v2.publication import PublicationService
        from tests.test_directory_service import FakeReader
        module=runner()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            scope=root/'scope.json'
            scope.write_text(json.dumps({'assinatura':'AlertAD-Autenticacoes','dominioDns':'example.test',
                'contas':[{'SID':'S-1-5-21-1-2-3-10','SamAccountName':'service-a','Enabled':True}]}))
            def factory(root,accounts,**kwargs):
                return DirectoryService(root,accounts,reader=FakeReader(),clock=lambda:NOW,poll_seconds=.02,**kwargs)
            def publication_factory(root,scope,*,clock):
                return PublicationService(root,scope,clock=clock,poll_seconds=.02)
            with patch.object(module,'state_directory',return_value=root), \
                    patch.object(module,'WindowsLogFactory',return_value=IntegratedLogFactory()), \
                    patch.object(module,'DirectoryService',side_effect=factory), \
                    patch.object(module,'PublicationService',side_effect=publication_factory), \
                    patch.object(module,'utcnow',return_value=NOW), \
                    patch('sys.argv',['run_hml.py','--profile','integrated','--directory-all','--recover-history',
                                      '--scope',str(scope),'--duration','1']),redirect_stdout(io.StringIO()):
                self.assertEqual(module.main(),0)
            snapshot=json.loads((root/'published/monitor.json').read_text())
            self.assertEqual(snapshot['updated_at_utc'],NOW.isoformat())
            self.assertEqual(snapshot['accounts'][0]['failure_events_today'],3)
            self.assertEqual(snapshot['accounts'][0]['password_expiry']['status'],'valid')
            self.assertTrue((root/'web_commands/commands.db').is_file())
            self.assertEqual(snapshot['health']['status'],'stopped')
