import importlib.util
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock

spec = importlib.util.spec_from_file_location('maintenance_notify', Path(__file__).resolve().parents[1] / 'notify.py')
notify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notify)


class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.config = dict(InfraEmails=['infra@example.invalid'], Channels=['email', 'teams'])

    def write(self, filename, events):
        (self.state / filename).write_text('\n'.join(json.dumps(e) for e in events), encoding='utf-8')

    def notice(self, preview=False):
        return dict(Id='2026-12-16/pager', Kind='pager', Preview=preview, To=['support@example.invalid'],
                    Cc=['infra@example.invalid'], Items=['synthetic'])

    def test_preview_is_never_sent(self):
        self.write('outbox.jsonl', [self.notice(True)])
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    def test_daily_deduplication_and_retry_per_channel_recipient(self):
        self.write('outbox.jsonl', [self.notice(), self.notice()])
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 2)
        seen = []
        def sender(payload):
            seen.append(payload)
            return payload['Channel'] == 'email'
        self.assertEqual(notify.dispatch(self.db, sender), 1)
        notify.ingest(self.db, self.state, self.config)
        retried = []
        self.assertEqual(notify.dispatch(self.db, lambda p: retried.append(p) or True), 0)
        self.assertEqual(len(retried), 1)
        self.assertTrue(all(p['Channel'] == 'teams' for p in retried))
        self.assertEqual(seen[0]['To'], ['infra@example.invalid'])
        self.assertEqual(seen[0]['Cc'], [])

    def test_monthly_previous_year_excludes_previews_and_next_month(self):
        self.write('actions.jsonl', [dict(OperationId=str(i), At=at, Status=status, Name='synthetic', Action='DeleteInactiveComputer')
                                  for i, (at, status) in enumerate([('2026-12-01T00:00:00', 'Succeeded'),
                                                                 ('2026-12-31T23:59:59', 'Succeeded'),
                                                                 ('2027-01-01T00:00:00', 'Succeeded'),
                                                                 ('2026-12-20T00:00:00', 'Preview'),
                                                                 ('2026-12-22T00:00:00', 'Intent')])])
        notify.ingest(self.db, self.state, self.config, today=date(2027, 1, 1), monthly=True)
        payload = json.loads(self.db.execute('SELECT payload FROM deliveries LIMIT 1').fetchone()[0])
        self.assertEqual(payload['Id'], 'monthly/2026-12')
        self.assertEqual(len(payload['Items']), 3)
        notify.ingest(self.db, self.state, self.config, today=date(2027, 1, 1), monthly=True)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 2)

    def test_v1_ignores_resolution_even_with_baseline_snapshot(self):
        notice = dict(self.notice(), Id='regional-resolution/synthetic', Kind='RegionalResolution/EST',
                      To=['admins@example.invalid'], Cc=[], Items=['Opcao 1', 'Outro destino: GroupGuid e RegionalDN'])
        baseline = self.state / 'baseline-regionais.json'
        baseline.write_text(json.dumps({'Requests': [{'Id': 'synthetic'}]}), encoding='utf-8')
        self.write('outbox.jsonl', [notice, notice])
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)
        baseline.write_text(json.dumps({'Requests': []}), encoding='utf-8')
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    def test_resolution_preview_and_missing_snapshot_never_enter_delivery_queue(self):
        notice = dict(self.notice(), Id='regional-resolution/synthetic', Kind='RegionalResolution/EST')
        self.write('outbox.jsonl', [notice])
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)
        (self.state / 'baseline-regionais.json').write_text(json.dumps({'Requests': [{'Id': 'synthetic'}]}), encoding='utf-8')
        self.write('outbox.jsonl', [dict(notice, Preview=True)])
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    def test_monthly_only_created_on_first(self):
        notify.ingest(self.db, self.state, self.config, today=date(2026, 12, 16), monthly=True)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 0)

    def test_v1_replaces_all_notice_recipients_with_infra(self):
        self.config['InfraEmails'] = ['infra@example.invalid', 'infra2@example.invalid']
        (self.state / 'baseline-regionais.json').write_text('not valid JSON', encoding='utf-8')
        self.write('outbox.jsonl', [dict(self.notice(), Kind='RegionalPending/EST/dc.example.invalid')])
        notify.ingest(self.db, self.state, self.config)
        payloads = [json.loads(row[0]) for row in self.db.execute('SELECT payload FROM deliveries')]
        self.assertEqual(len(payloads), 3)
        for payload in payloads:
            self.assertEqual(payload['To'], sorted(self.config['InfraEmails']))
            self.assertEqual(payload['Cc'], [])
            if payload['Channel'] == 'teams':
                self.assertIn(payload['Recipient'], self.config['InfraEmails'])

    def test_v1_reroutes_legacy_pending_monthly_and_discards_baseline_alert(self):
        notify.ingest(self.db, self.state, self.config)
        monthly = dict(self.notice(), Id='monthly/2026-11', Kind='Relatorio AD 11/2026', Part=1, Parts=1)
        baseline = dict(monthly, Id='regional-resolution/old', Kind='RegionalResolution/EST')
        for key, payload in [
            ('old-month-email', dict(monthly, Channel='email', Recipient=None)),
            ('old-month-teams', dict(monthly, Channel='teams', Recipient='support@example.invalid')),
            ('old-baseline', dict(baseline, Channel='email', Recipient=None)),
        ]:
            self.db.execute('INSERT INTO deliveries(id,payload) VALUES (?,?)', (key, json.dumps(payload)))
        self.db.commit()
        notify.ingest(self.db, self.state, self.config, today=date(2026, 12, 2), monthly=True)
        payloads = [json.loads(row[0]) for row in self.db.execute('SELECT payload FROM deliveries')]
        self.assertEqual(len(payloads), 2)
        self.assertTrue(all(payload['Id'] == monthly['Id'] and payload['Items'] == monthly['Items'] for payload in payloads))
        self.assertTrue(all(payload['To'] == self.config['InfraEmails'] and not payload['Cc'] for payload in payloads))
        self.assertEqual([p['Recipient'] for p in payloads if p['Channel'] == 'teams'], self.config['InfraEmails'])

    def test_v1_rerouting_preserves_already_sent_delivery(self):
        notify.ingest(self.db, self.state, self.config)
        notice = dict(self.notice(), Channel='teams', Part=1, Parts=1)
        sent_key = f"{notice['Id']}/teams/infra@example.invalid/1"
        self.db.execute('INSERT INTO deliveries(id,payload,sent) VALUES (?,?,1)',
                        (sent_key, json.dumps(dict(notice, Recipient='infra@example.invalid'))))
        self.db.execute('INSERT INTO deliveries(id,payload) VALUES (?,?)',
                        ('old-support', json.dumps(dict(notice, Recipient='support@example.invalid'))))
        self.db.commit()
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT sent FROM deliveries WHERE id=?', (sent_key,)).fetchone()[0], 1)

    def test_empty_infra_configuration_preserves_legacy_pending(self):
        notify.ingest(self.db, self.state, self.config)
        payload = dict(self.notice(), Channel='teams', Recipient='support@example.invalid', Part=1)
        self.db.execute('INSERT INTO deliveries(id,payload) VALUES (?,?)', ('legacy', json.dumps(payload)))
        self.db.commit()
        self.config['InfraEmails'] = ['   ']
        with self.assertRaises(ValueError):
            notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries WHERE id=? AND sent=0', ('legacy',)).fetchone()[0], 1)

    def test_v1_rerouting_keeps_delivery_confirmed_after_pending_read(self):
        notify.ingest(self.db, self.state, self.config)
        payload = dict(self.notice(), Channel='teams', Recipient='support@example.invalid', Part=1)
        self.db.execute('INSERT INTO deliveries(id,payload) VALUES (?,?)', ('legacy', json.dumps(payload)))
        self.db.commit()
        connection = self.db

        class RacingConnection:
            def execute(self, query, parameters=()):
                if query.startswith('DELETE FROM deliveries') and parameters == ('legacy',):
                    connection.execute('UPDATE deliveries SET sent=1 WHERE id=?', ('legacy',))
                return connection.execute(query, parameters)

            def commit(self):
                connection.commit()

        notify.ingest(RacingConnection(), self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT sent FROM deliveries WHERE id=?', ('legacy',)).fetchone()[0], 1)

    def test_monthly_reports_only_inactivity_actions(self):
        events = [dict(OperationId=str(i), At='2026-12-17T12:30:00', Status=status,
                       Name=action, Action=action)
                  for i, (action, status) in enumerate([
                      ('DisableUser', 'Succeeded'), ('DeleteInactiveComputer', 'Succeeded'),
                      ('DeleteInactiveComputer', 'Intent'), ('DeleteMicrosoftHostname', 'Succeeded'),
                      ('DeleteMicrosoftHostname', 'Intent'), ('pager', 'Succeeded')])]
        self.write('actions.jsonl', events)
        notify.ingest(self.db, self.state, self.config, today=date(2027, 1, 1), monthly=True)
        payload = json.loads(self.db.execute('SELECT payload FROM deliveries LIMIT 1').fetchone()[0])
        self.assertEqual(len(payload['Items']), 3)
        self.assertFalse(any('DeleteMicrosoftHostname' in item or '| pager |' in item for item in payload['Items']))

    def test_pager_message_alerts_only_empty_values_without_mutation(self):
        text = notify.message(self.notice())
        self.assertIn('Pager vazio', text)
        self.assertIn('somente espacos', text)
        self.assertNotIn('digitos numericos', text)
        self.assertIn('atributo nao e alterado', text)

    def test_reconciled_no_change_is_not_an_unresolved_action(self):
        event = dict(OperationId='synthetic', At='2026-12-16T00:00:00', Name='synthetic', Action='DisableUser')
        self.write('actions.jsonl', [dict(event, Status='Intent'), dict(event, Status='ReconciledNoChange')])
        notify.ingest(self.db, self.state, self.config, today=date(2027, 1, 1), monthly=True)
        payload = json.loads(self.db.execute('SELECT payload FROM deliveries LIMIT 1').fetchone()[0])
        self.assertEqual(payload['Items'], [])

    def test_transport_failure_preserves_pending(self):
        self.write('outbox.jsonl', [self.notice()])
        notify.ingest(self.db, self.state, self.config)
        def fail(payload):
            raise RuntimeError('synthetic transport failure')
        self.assertEqual(notify.dispatch(self.db, fail), 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries WHERE sent=0').fetchone()[0], 2)

    def test_unified_review_explains_each_infra_case(self):
        for kind, expected in [('UnknownHostname', 'hostname desconhecido'),
                               ('CreationUnknown', 'whenCreated'),
                               ('ProtectedMicrosoftHostname', 'Exclusao bloqueada')]:
            with self.subTest(kind=kind):
                notice = dict(self.notice(), Kind=kind + '/dc.example.invalid')
                self.assertIn(expected, notify.message(notice))

    def test_regional_pending_alert_uses_the_updated_folder(self):
        notice = dict(self.notice(), Kind='RegionalPending/EST/dc.example.invalid')
        text = notify.message(notice)
        self.assertIn('Regionais/Computadores', text)
        self.assertNotIn('CN=Computers', text)

    def test_large_inventory_is_partitioned_without_losing_items(self):
        notice = self.notice()
        notice['Items'] = [f'synthetic-{i}' for i in range(93)]
        self.write('outbox.jsonl', [notice])
        notify.ingest(self.db, self.state, self.config)
        payloads = [json.loads(row[0]) for row in self.db.execute('SELECT payload FROM deliveries')]
        email = [p for p in payloads if p['Channel'] == 'email']
        self.assertEqual([len(p['Items']) for p in email], [40, 40, 13])
        self.assertEqual(sum((p['Items'] for p in email), []), notice['Items'])

    def test_graph_email_preserves_cc_and_escapes_html(self):
        notice = dict(self.notice(), Channel='email', Items=['<script>synthetic</script>'])
        with patch.dict(notify.os.environ, {'M365_SENDER_UPN': 'sender@example.invalid'}), \
             patch('alertad.graph.ClientCredentialTokenProvider') as provider, \
             patch('requests.post', return_value=Mock(status_code=202)) as post:
            provider.return_value.get_token.return_value = 'synthetic'
            self.assertTrue(notify.send_notice(notice))
        payload = post.call_args.kwargs['json']['message']
        self.assertEqual(payload['ccRecipients'], [{'emailAddress': {'address': 'infra@example.invalid'}}])
        self.assertIn('&lt;script&gt;', payload['body']['content'])


if __name__ == '__main__':
    unittest.main()
