from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from scripts.preview_alertad_v2 import create_v2_demo_app,PasswordFacts
from services.alertad_monitoring import monitor_data,manual_refresh_data
from services.alertad_notifications import load_alertad_notifications


class MacroIntegrationTests(unittest.TestCase):
    def test_grouped_teams_preserves_account_bell_and_monthly_counts_with_legacy_notices(self):
        import json
        from alertad_v2.directory_tasks import identity
        for sid,name in self.scenario.accounts.items():
            if name!='Fortinet':
                self.scenario.passwords[sid]=PasswordFacts(self.scenario.now-timedelta(days=8),
                                                          self.scenario.now-timedelta(days=98))
        self.scenario.now+=timedelta(days=1)
        self.scenario.step()
        summary=next(row for row in self.scenario.directory.notices() if row['channel']=='teams')
        self.assertEqual(summary['kind'],'password_expired_summary')
        before=self.client.get('/api/admin-monitor/ad').get_json()
        before_ids={row['notification_id'] for row in before['alerts'] if row['title']=='Senha expirada'}
        self.assertEqual(len(before_ids),2)
        self.assertEqual(sum(row['expired'] for row in before['monthly_summary']['months']),2)
        with self.scenario.directory._transaction():
            for account in json.loads(summary['payload_json'])['accounts']:
                self.scenario.directory._notice(identity('expired',account['cycle'],summary['day'],'teams'),
                    account['account'],'password_expired','teams',summary['day'],account['cycle'],
                    account['expired_days'],created_at=self.scenario.now)
        self.scenario.step()
        after=self.client.get('/api/admin-monitor/ad').get_json()
        self.assertEqual({row['notification_id'] for row in after['alerts'] if row['title']=='Senha expirada'},before_ids)
        self.assertEqual(sum(row['expired'] for row in after['monthly_summary']['months']),2)

    def test_expiry_is_visible_immediately_but_notified_only_after_seven_days(self):
        data=self.client.get('/api/admin-monitor/ad').get_json()
        account=next(row for row in data['accounts'] if row['account_name']=='svc.exemplo')
        self.assertEqual(account['password_expiry']['status'],'expired')
        self.assertFalse(any(row.get('account_alert_kind')=='password_expiring' for row in data['alerts']))
        self.assertFalse(any(row['title']=='Senha expirada' for row in data['alerts']))
        self.assertEqual(sum(row['expired'] for row in data['monthly_summary']['months']),0)
        self.scenario.now+=timedelta(days=5)
        self.scenario.step()
        notices=self.client.get('/api/notifications').get_json()['notifications']
        self.assertTrue(any('Expirada h' in row['message'] and '7 dia(s)' in row['message'] for row in notices))

    def test_monthly_chart_counts_two_lock_alerts_for_same_account_without_replay(self):
        sid=next(sid for sid,name in self.scenario.accounts.items() if name=='adm.exemplo')
        for action in ('lock','unlock','lock','duplicate'):
            response=self.client.post('/simulation',json={'sid':sid,'action':action})
            self.assertEqual(response.status_code,200)
        data=self.client.get('/api/admin-monitor/ad').get_json()
        self.assertEqual(sum(month['lockouts'] for month in data['monthly_summary']['months']),2)
        self.assertEqual(len([row for row in self.scenario.effects.alerts()
                              if row['account_id']==sid and row['kind']=='locked']),2)
        account=next(row for row in data['accounts'] if row['account_sid']==sid)
        self.assertTrue(account['locked_out'])
        ranking=data['monthly_summary']['account_ranking']
        self.assertEqual(ranking['month'],'2026-12')
        entry=next(row for row in ranking['accounts'] if row['account_sid']==sid)
        self.assertEqual(entry['lockouts'],2)
        self.assertEqual(entry['total'],entry['access']+entry['lockouts']+entry['expired'])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=create_v2_demo_app(self.temp.name)
        self.scenario=self.app.config['V2_SCENARIO']
        self.client=self.app.test_client()

    def tearDown(self):
        self.scenario.close()
        self.temp.cleanup()

    def test_approved_page_monitor_notifications_and_details_share_actual_v2_effects(self):
        self.assertEqual(self.client.get('/admin-logins?area=ad').status_code,200)
        data=self.client.get('/api/admin-monitor/ad').get_json()
        self.assertEqual(len(data['accounts']),3)
        fortinet=next(row for row in data['accounts'] if row['account_name']=='Fortinet')
        self.assertEqual(fortinet['failure_events_today'],3)
        self.assertEqual(fortinet['severity'],'normal')
        sid=data['accounts'][0]['account_sid']
        details=self.client.get('/api/admin-monitor/ad/'+sid).get_json()
        self.assertEqual(len(details['authentications']),3)
        notices=self.client.get('/api/notifications').get_json()['notifications']
        self.assertTrue(any('Tentativas de login (1h): 3' in row['message'] for row in notices))
        self.assertTrue(all('IP:' not in row['message'] and 'Origem:' not in row['message'] for row in notices))

    def test_manual_reset_updates_screen_without_repeating_notice_intents(self):
        sid=next(sid for sid,name in self.scenario.accounts.items() if name=='svc.exemplo')
        before=len(self.scenario.directory.notices())
        self.client.post('/simulation',json={'sid':sid,'action':'password_reset'})
        response=self.client.post('/api/admin-monitor/ad-refresh').get_json()
        self.assertEqual(response['status'],'done')
        data=self.client.get('/api/admin-monitor/ad').get_json()
        account=next(row for row in data['accounts'] if row['account_sid']==sid)
        self.assertEqual(account['password_expiry']['status'],'valid')
        self.assertEqual(account['password_expiry']['days_remaining'],90)
        self.assertEqual(len(self.scenario.directory.notices()),before)

    def test_authorization_scope_and_origin_guards_precede_data_access(self):
        for function in (monitor_data,manual_refresh_data):
            with self.assertRaises(PermissionError):
                function(self.scenario.config,authorized=False,environ={})
        self.assertEqual(load_alertad_notifications(self.scenario.config,authorized=False,environ={}),[])
        self.assertEqual(self.client.get('/api/admin-monitor/ad/other-account').status_code,400)
        self.assertEqual(self.client.post('/api/admin-monitor/ad-refresh',headers={'Origin':'https://outside.example.test'}).status_code,403)

    def test_stale_projection_is_not_presented_as_healthy_collection(self):
        data=monitor_data(self.scenario.config,authorized=True,environ={},now=self.scenario.now+timedelta(minutes=2))
        self.assertTrue(data['health_message'])
        self.assertTrue(all(row['access_data_available'] is False for row in data['accounts']))

    def test_duplicate_does_not_repeat_daily_count_or_alerts(self):
        before=self.client.get('/api/admin-monitor/ad').get_json()
        sid=next(iter(self.scenario.accounts))
        self.client.post('/simulation',json={'sid':sid,'action':'duplicate'})
        after=self.client.get('/api/admin-monitor/ad').get_json()
        self.assertEqual([row['failure_events_today'] for row in before['accounts']],
                         [row['failure_events_today'] for row in after['accounts']])
        self.assertEqual(len(before['alerts']),len(after['alerts']))
