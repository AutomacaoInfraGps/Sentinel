from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.preview_admin_monitor import create_demo_app
from services.alertad_monitoring import monitor_data


class AdminMonitoringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_demo_app(Path(self.temp.name))
        self.client = self.app.test_client()

    def test_demo_serves_actual_template_and_shell(self):
        response = self.client.get('/admin-logins?area=ad')
        self.assertEqual(200, response.status_code)
        text = response.get_data(as_text=True)
        for expected in ('Active Directory','Fortinet','AlertAD - Histórico',
                         'notificationLauncher','sofiaLauncher','sidebar','data-simulation="advance"'):
            self.assertIn(expected,text)
        self.assertNotIn('id="searchInput"',text)

    def test_manual_refresh_uses_worker_and_confirms_synthetic_reset_without_messages(self):
        from datetime import timedelta
        from services.alertad_v1.src.alertad.contracts import DirectoryPasswordExpiry
        with tempfile.TemporaryDirectory() as folder:
            app = create_demo_app(Path(folder), password_expiry=True)
            scenario = app.config['SCENARIO']
            client = app.test_client()
            account = scenario.accounts[6]
            sid = account['SID']
            before = client.get('/api/admin-monitor/ad').json
            scenario.password_data[sid] = DirectoryPasswordExpiry(scenario.now+timedelta(days=90), scenario.now)
            result = client.post('/api/admin-monitor/ad-refresh').json
            self.assertEqual('done', result['status'])
            self.assertEqual(8, result['checked'])
            self.assertEqual(result, client.get('/api/admin-monitor/ad-refresh/'+result['id']).json)
            self.assertEqual(result['id'], client.post('/api/admin-monitor/ad-refresh').json['id'])
            after = client.get('/api/admin-monitor/ad').json
            self.assertEqual('valid', next(a for a in after['accounts'] if a['account_sid']==sid)['password_expiry']['status'])
            self.assertEqual(before['status']['events'], after['status']['events'])
            self.assertEqual(0, after['status']['pending_deliveries'])
            self.assertEqual(403, client.post('/api/admin-monitor/ad-refresh', headers={'Origin':'https://external.invalid'}).status_code)

    def test_simulation_flows_through_worker_to_monitor_and_bell(self):
        initial = self.client.get('/api/admin-monitor/ad').json
        self.assertEqual(8,len(initial['accounts']))
        account = next(item for item in initial['accounts'] if item['account_name']=='svc.nova')
        sid = account['account_sid']
        self.assertEqual(0,account['events_today'])
        for _ in range(2):
            self.assertEqual(200,self.client.post('/simulation',json={'action':'failure','sid':sid}).status_code)
        data = self.client.get('/api/admin-monitor/ad').json
        self.assertEqual('warning',next(item for item in data['accounts'] if item['account_sid']==sid)['severity'])
        self.client.post('/simulation',json={'action':'failure','sid':sid})
        data = self.client.get('/api/admin-monitor/ad').json
        self.assertEqual('critical',next(item for item in data['accounts'] if item['account_sid']==sid)['severity'])
        self.client.post('/simulation',json={'action':'lock','sid':sid})
        self.assertEqual(1,next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid']==sid)['locked_out'])
        self.client.post('/simulation',json={'action':'advance','sid':sid})
        self.assertEqual(0,next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid']==sid)['locked_out'])
        detail = self.client.get('/api/admin-monitor/ad/'+sid).json
        self.assertIn('ad_unlocked',{item['kind'] for item in detail['lockouts']})
        self.assertTrue(self.client.get('/api/notifications').json['notifications'])

    def test_histories_page_and_database_reads_do_not_modify_bytes(self):
        scenario = self.app.config['SCENARIO']
        path = scenario.store.database_path
        before = path.read_bytes()
        first = self.client.get('/api/admin-monitor/ad?limit=2').json
        second = self.client.get('/api/admin-monitor/ad?limit=2&offset=2').json
        self.assertTrue(first['has_more'])
        self.assertTrue({a['notification_id'] for a in first['alerts']}.isdisjoint(
                        {a['notification_id'] for a in second['alerts']}))
        self.client.get('/api/admin-monitor/ad/'+scenario.accounts[0]['SID'])
        self.assertEqual(before,path.read_bytes())

    def idle_sid(self):
        return next(item['account_sid'] for item in self.client.get('/api/admin-monitor/ad').json['accounts']
                    if item['account_name'] == 'svc.nova')

    def action(self, action, sid):
        self.assertEqual(200, self.client.post('/simulation', json={'action': action, 'sid': sid}).status_code)

    def test_protocols_duplicates_and_bell_share_stable_alerts(self):
        sid = self.idle_sid()
        self.action('protocols', sid)
        account = next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid'] == sid)
        self.assertEqual(3, account['failure_events_today'])
        self.assertEqual(1, account['failures_last_hour'])
        first = self.client.get('/api/admin-monitor/ad/' + sid).json
        bell = self.client.get('/api/notifications').json
        self.action('duplicate', sid)
        self.assertEqual(first, self.client.get('/api/admin-monitor/ad/' + sid).json)
        self.assertEqual(bell['notifications'], self.client.get('/api/notifications').json['notifications'])
        self.action('failure', sid)
        warnings = self.client.get('/api/notifications').json['notifications']
        notice = next(item for item in warnings if item['device'] == 'svc.nova')
        self.assertEqual('warning', notice['severity'])
        self.assertEqual('/admin-logins?area=ad&account=' + sid, notice['url'])
        self.assertIn('Tentativas de login (1h): 4', notice['message'])
        self.action('duplicate', sid)
        self.assertEqual(warnings, self.client.get('/api/notifications').json['notifications'])
        self.action('success', sid)
        self.assertEqual(1, next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts']
                                if item['account_sid'] == sid)['success_events_today'])
        self.assertEqual(0, self.app.config['SCENARIO'].store.status_counts()['pending'])

    def test_screen_state_stops_checks_after_two_extras_and_new_lock_rearms(self):
        sid = self.idle_sid()
        self.action('lock', sid)
        self.action('hold', sid)
        for action in ('advance', 'advance5', 'advance5', 'advance5'):
            self.action(action, sid)
        details = self.client.get('/api/admin-monitor/ad/' + sid).json
        self.assertEqual(3, sum(item['kind'] == 'ad_locked' for item in details['lockouts']))
        account = next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid'] == sid)
        self.assertEqual(1, account['locked_out'])
        self.assertIsNone(account['next_check_at_utc'])
        self.assertEqual('lockout_checks_exhausted', account['check_error'])
        self.action('lock', sid)
        self.action('release', sid)
        self.action('advance', sid)
        account = next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid'] == sid)
        self.assertEqual(0, account['locked_out'])
        self.assertIsNone(account['next_check_at_utc'])
        self.assertTrue(any(item['device'] == 'svc.nova' and item['severity'] == 'info'
                            for item in self.client.get('/api/notifications').json['notifications']))

    def test_unavailable_ad_preserves_screen_state_and_explicit_unlock_clears_it(self):
        sid = self.idle_sid()
        self.action('lock', sid)
        self.action('unavailable', sid)
        for action in ('advance', 'advance5', 'advance5', 'advance5'):
            self.action(action, sid)
        account = next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid'] == sid)
        self.assertEqual(1, account['locked_out'])
        self.assertEqual('ad_unavailable', account['check_error'])
        self.assertIsNone(account['next_check_at_utc'])
        self.action('unlock', sid)
        account = next(item for item in self.client.get('/api/admin-monitor/ad').json['accounts'] if item['account_sid'] == sid)
        self.assertEqual(0, account['locked_out'])
        self.assertIsNone(account['check_error'])

    def test_bell_read_clear_and_new_alert_are_independent_of_history(self):
        sid = self.idle_sid()
        for _ in range(2):
            self.action('failure', sid)
        notifications = self.client.get('/api/notifications').json['notifications']
        notice = next(item for item in notifications if item['device'] == 'svc.nova')
        self.assertEqual(200, self.client.post('/api/notifications/seen', json={'ids':[notice['id']]}).status_code)
        self.assertTrue(next(item for item in self.client.get('/api/notifications').json['notifications']
                             if item['id'] == notice['id'])['read'])
        self.client.post('/api/notifications/clear', json={'ids':[notice['id']]})
        self.assertNotIn(notice['id'], {item['id'] for item in self.client.get('/api/notifications').json['notifications']})
        self.assertIn(notice['id'], {item['notification_id'] for item in self.client.get('/api/admin-monitor/ad').json['alerts']})
        self.action('failure', sid)
        critical = next(item for item in self.client.get('/api/notifications').json['notifications'] if item['device'] == 'svc.nova')
        self.assertEqual('critical', critical['severity'])
        self.assertFalse(critical['read'])

    def test_unauthorized_access_does_not_create_reader_or_parse_config(self):
        factory = Mock()
        with self.assertRaises(PermissionError):
            monitor_data(None,authorized=False,reader_factory=factory)
        factory.assert_not_called()

    def test_complete_accounts_are_not_limited_to_first_page(self):
        reader = Mock()
        reader.list_accounts.side_effect = [tuple({'account_sid':str(i)} for i in range(500)), ({'account_sid':'500'},)]
        reader.list_recent.return_value=()
        from dataclasses import dataclass
        @dataclass
        class Status:
            database_mode: str='dry_run'
        reader.status.return_value=Status()
        data = monitor_data(self.app.config['SCENARIO'].config,authorized=True,environ={},reader_factory=Mock(return_value=reader))
        self.assertEqual(501,len(data['accounts']))
        self.assertEqual(500,reader.list_accounts.call_args.kwargs['offset'])

    def test_fortinet_overlapping_states_do_not_duplicate_devices(self):
        from flask import render_template
        from services.fortinet_monitoring import classify_snapshot
        device={'nome':'test','tipo':'fortianalyzer','admins':['admin','new.admin'],
                'novos':['new.admin'],'removidos':[],'sem_permissao':True,
                'consulta_indisponivel':True,'offline':False,'monitoramento_limitado':False}
        def render_device():
            snapshot=classify_snapshot({'dispositivos':{'test':device}})
            with self.app.test_request_context('/admin-logins'):
                text=render_template('components/admin_fortinet.html',**snapshot,
                    baseline={'test':['admin']},admin_eventos=[])
            return text,snapshot

        text,snapshot=render_device()
        self.assertEqual(1,text.count('data-nome="test"'))
        self.assertEqual(0,snapshot['total_alertas'])
        self.assertEqual(1,snapshot['total_indisponivel'])
        self.assertIn('data-state="indisponivel"',text)
        self.assertNotIn('method="POST"',text)
        self.assertNotIn('new.admin',text)

        # Offline não bloqueia aprovação quando a consulta de admins é válida.
        device.update(sem_permissao=False,consulta_indisponivel=False,
                      consulta_valida=True,offline=True)
        text,snapshot=render_device()
        self.assertEqual(1,text.count('data-nome="test"'))
        self.assertEqual(1,snapshot['total_alertas'])
        self.assertEqual(1,snapshot['total_offline'])
        self.assertEqual(0,snapshot['total_indisponivel'])
        self.assertIn('data-state="alerta offline"',text)
        self.assertIn('method="POST"',text)
        self.assertIn('new.admin',text)

    def test_inactive_or_unknown_accounts_and_bad_pages_rejected(self):
        scenario = self.app.config['SCENARIO']
        with self.assertRaises(LookupError):
            monitor_data(scenario.config,authorized=True,environ={},sid='not-in-scope')
        for path in ('/api/admin-monitor/ad?offset=-1','/api/admin-monitor/ad?limit=1000'):
            self.assertEqual(400,self.client.get(path).status_code)

    def test_password_expiry_preview_api_and_persistent_bell_until_daily_reset_check(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_demo_app(Path(folder), password_expiry=True)
            client = app.test_client()
            scenario = app.config['SCENARIO']
            sid = scenario.accounts[5]['SID']
            page = client.get('/admin-logins?area=ad').get_data(as_text=True)
            self.assertIn('data-simulation="advance_day"', page)
            self.assertIn('data-simulation="password_reset"', page)
            self.assertLess(page.index('data-sort-header="validity"'), page.index('data-sort-header="status"'))
            self.assertIn('data-sort-column="validity"', page)
            self.assertNotIn('data-sort-column="failures-hour"', page)
            self.assertNotIn('sort-secondary', page)
            self.assertIn('aria-sort="none"', page)
            self.assertNotIn('id="ad-sort"', page)
            self.assertNotIn('Totais diários representam eventos recebidos.', page)
            accounts = client.get('/api/admin-monitor/ad').get_json()['accounts']
            expired = next(a for a in accounts if a['account_sid'] == sid)
            self.assertEqual('expired', expired['password_expiry']['status'])
            self.assertEqual(0, expired['password_expiry']['expired_days'])
            notices = client.get('/api/notifications').get_json()['notifications']
            notice = next(n for n in notices if n['id'].startswith('alertad:password:')
                          and n['device'] == expired['account_name'])
            self.assertTrue(notice['persistent'])
            self.assertIn('Senha expirada há 0 dia(s)', notice['message'])
            self.assertIn('account=' + sid, notice['url'])
            client.post('/api/notifications/clear', json={'ids': [notice['id']]})
            notices = client.get('/api/notifications').get_json()['notifications']
            self.assertIn(notice['id'], {n['id'] for n in notices})
            client.post('/simulation', json={'action': 'password_reset', 'sid': sid})
            # A rotina diária não é forçada pela troca no diretório simulado.
            self.assertIn(notice['id'], {n['id'] for n in client.get('/api/notifications').get_json()['notifications']})
            client.post('/simulation', json={'action': 'advance_day', 'sid': sid})
            self.assertNotIn(notice['id'], {n['id'] for n in client.get('/api/notifications').get_json()['notifications']})
        self.assertEqual(403,self.client.get('/api/admin-monitor/ad',headers={'Host':'other.example'}).status_code)
        self.assertEqual(403,self.client.post('/simulation',json={},headers={'Origin':'https://other.example'}).status_code)


class MonitorRoutePermissionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Isola a função real sem inicializar os clientes corporativos de web_config.
        import ast
        from flask import Flask, current_app, jsonify, request
        source = (Path(__file__).resolve().parents[2]/'web_config.py').read_text(encoding='utf-8-sig')
        tree=ast.parse(source)
        nodes=[item for item in tree.body if isinstance(item,ast.FunctionDef) and item.name in {'api_admin_monitor_ad','api_admin_monitor_refresh'}]
        for node in nodes:
            assert any(isinstance(item,ast.Name) and item.id=='login_required' for item in node.decorator_list)
        cls.app=Flask('monitor-route-test')
        cls.namespace={'app':cls.app,'login_required':lambda function:function,
                       'current_app':current_app,'jsonify':jsonify,'request':request,
                       'ENV_CONFIG':{},'_current_user_groups':lambda:[],
                       'can_operate_sentinel':lambda groups:False,'monitor_data':Mock(), 'manual_refresh_data':Mock()}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'web_config.py','exec'),cls.namespace)

    def setUp(self):
        self.client=self.app.test_client()

    def test_operator_required_before_reading_source(self):
        read=Mock()
        with patch.dict(self.namespace,can_operate_sentinel=lambda groups:False,monitor_data=read):
            self.assertEqual(403,self.client.get('/api/admin-monitor/ad').status_code)
            read.assert_not_called()

    def test_bad_parameters_and_source_errors_do_not_expose_config(self):
        read=Mock(side_effect=RuntimeError('secret database path'))
        with patch.dict(self.namespace,can_operate_sentinel=lambda groups:True,monitor_data=read):
            self.assertEqual(400,self.client.get('/api/admin-monitor/ad?offset=bad').status_code)
            read.assert_not_called()
            response=self.client.get('/api/admin-monitor/ad')
            self.assertEqual(503,response.status_code)
            self.assertNotIn('secret database',response.get_data(as_text=True))

    def test_manual_refresh_requires_operator_and_rejects_foreign_origin(self):
        command=Mock()
        with patch.dict(self.namespace,can_operate_sentinel=lambda groups:False,manual_refresh_data=command):
            self.assertEqual(403,self.client.post('/api/admin-monitor/ad-refresh').status_code)
            self.assertEqual(403,self.client.get('/api/admin-monitor/ad-refresh/test').status_code)
            command.assert_not_called()
        with patch.dict(self.namespace,can_operate_sentinel=lambda groups:True,manual_refresh_data=command):
            self.assertEqual(403,self.client.post('/api/admin-monitor/ad-refresh',headers={'Origin':'https://external.invalid'}).status_code)
            command.assert_not_called()

    def test_manual_refresh_reports_pending_and_sanitizes_failures(self):
        command=Mock(return_value={'status':'pending','id':'synthetic'})
        with patch.dict(self.namespace,can_operate_sentinel=lambda groups:True,manual_refresh_data=command):
            self.assertEqual(202,self.client.post('/api/admin-monitor/ad-refresh').status_code)
            command.side_effect=RuntimeError('secret database path')
            response=self.client.post('/api/admin-monitor/ad-refresh')
            self.assertEqual(503,response.status_code)
            self.assertNotIn('secret database',response.get_data(as_text=True))


if __name__=='__main__':
    unittest.main()
