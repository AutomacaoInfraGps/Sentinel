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
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 3)
        seen = []
        def sender(payload):
            seen.append(payload)
            return payload['Channel'] == 'email'
        self.assertEqual(notify.dispatch(self.db, sender), 2)
        notify.ingest(self.db, self.state, self.config)
        retried = []
        self.assertEqual(notify.dispatch(self.db, lambda p: retried.append(p) or True), 0)
        self.assertEqual(len(retried), 2)
        self.assertTrue(all(p['Channel'] == 'teams' for p in retried))
        self.assertEqual(seen[0]['Cc'], ['infra@example.invalid'])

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

    def test_regional_resolution_deduplicates_and_removes_obsolete_pending(self):
        notice = dict(self.notice(), Id='regional-resolution/synthetic', Kind='RegionalResolution/EST',
                      To=['admins@example.invalid'], Cc=[], Items=['Opcao 1', 'Outro destino: GroupGuid e RegionalDN'])
        baseline = self.state / 'baseline-regionais.json'
        baseline.write_text(json.dumps({'Requests': [{'Id': 'synthetic'}]}), encoding='utf-8')
        self.write('outbox.jsonl', [notice, notice])
        notify.ingest(self.db, self.state, self.config)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries').fetchone()[0], 2)
        text = notify.message(notice)
        self.assertIn('Decisao administrativa', text)
        self.assertIn('Outro destino', text)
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
        self.assertEqual(notify.dispatch(self.db, fail), 3)
        self.assertEqual(self.db.execute('SELECT count(*) FROM deliveries WHERE sent=0').fetchone()[0], 3)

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
