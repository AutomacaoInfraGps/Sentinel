import io
import json
import os
import unittest
from unittest.mock import Mock, MagicMock, patch
from urllib.error import HTTPError
from uuid import uuid4
from services.access_review_v1 import automate, configure_automate
from services.access_review_v1.windows_sessions import SessionError


URL = ('https://example.logic.azure.com/workflows/abc/triggers/manual/paths/invoke'
       '?api-version=2016-06-01&sp=%2Ftriggers%2Fmanual%2Frun&sv=1.0&sig=SYNTHETIC_SECRET')


class SignedUrlTest(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.get_many.return_value = {automate.SIGNED_URL_REFERENCE: URL}

    def test_signed_mode_has_no_entra_requirement_or_secret_in_configuration(self):
        with patch.dict(os.environ, {'SENTINEL_AUTOMATE_AUTH': 'sas',
                        'SENTINEL_AUTOMATE_WINDOWS_ACCOUNT': 'DOMAIN\\svc'}, clear=True), \
             patch.object(automate, 'JsonSecretStore', return_value=self.store):
            config = automate.configuration()
            self.assertEqual(config, (None, None, None, 'DOMAIN\\svc'))
            self.assertNotIn('SYNTHETIC_SECRET', repr(config))
            self.assertFalse(automate.enabled())

    def test_post_sends_only_execution_id_without_oauth(self):
        execution_id = str(uuid4())
        with patch.object(automate, 'JsonSecretStore', return_value=self.store), \
             patch.object(automate, '_post', return_value=(202, b'')) as post:
            automate.trigger(execution_id, (None, None, None, 'DOMAIN\\svc'))
        url, body, headers = post.call_args.args
        self.assertEqual(url, URL)
        self.assertEqual(json.loads(body), {'execution_id': execution_id})
        self.assertNotIn('Authorization', headers)
        self.assertEqual(post.call_count, 1)

    def test_oauth_still_uses_entra_token(self):
        self.store.get_many.return_value = {'access-review/automate/client-secret': 'SYNTHETIC_CLIENT_SECRET'}
        with patch.object(automate, 'JsonSecretStore', return_value=self.store), \
             patch.object(automate, '_post', side_effect=[(200, b'{"access_token":"SYNTHETIC_TOKEN"}'), (202, b'')]) as post:
            automate.trigger(str(uuid4()), ('tenant', 'client', 'https://x.logic.azure.com/path', 'DOMAIN\\svc'))
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args.args[2]['Authorization'], 'Bearer SYNTHETIC_TOKEN')

    def test_invalid_destinations_and_signatures_fail_without_revealing_url(self):
        for bad in (URL.replace('https:', 'http:'), URL.replace('example.logic.azure.com', 'evil.example'),
                    URL.replace('example.logic.azure.com', 'example.logic.azure.com.evil.example'),
                    URL.replace('example.logic.azure.com', 'user:pass@example.logic.azure.com'),
                    URL + '#fragment', URL + '&sig=duplicate', URL.replace('sig=', 'SIG='),
                    URL.replace('SYNTHETIC_SECRET', ''), URL.replace('/paths/invoke', '/other'),
                    URL.replace('https://', 'https://\n'), URL.replace('example.logic.azure.com', 'example.logic.azure.com:1234')):
            with self.subTest(url='redacted'), self.assertRaises(SessionError) as caught:
                automate.validate_endpoint(bad, signed=True)
            self.assertNotIn('SYNTHETIC_SECRET', str(caught.exception))
        self.assertEqual(automate.validate_endpoint(URL, signed=True), URL)
        modern = URL.replace('example.logic.azure.com', 'example.environment.api.powerplatform.com')
        self.assertEqual(automate.validate_endpoint(modern, signed=True), modern)

    def test_oauth_never_accepts_a_signature_in_environment(self):
        with self.assertRaises(SessionError):
            automate.validate_endpoint(URL)
        with self.assertRaises(SessionError):
            automate.validate_endpoint(URL.replace('sig=', '%73ig='))

    def test_http_exception_logs_only_safe_metadata_and_never_retries(self):
        with patch.object(automate, 'JsonSecretStore', return_value=self.store), \
             patch.object(automate, '_post', side_effect=HTTPError(URL, 403, URL, {}, None)) as post, \
             self.assertLogs(automate.LOG, level='ERROR') as logs, \
             self.assertRaises(SessionError) as caught:
            automate.trigger(str(uuid4()), (None, None, None, 'DOMAIN\\svc'))
        self.assertNotIn('SYNTHETIC_SECRET', str(caught.exception) + str(logs.output))
        self.assertIn('http_status=403', str(logs.output))
        self.assertTrue(caught.exception.__suppress_context__)
        post.assert_called_once()

    def test_missing_or_inaccessible_vault_is_sanitized(self):
        self.store.get_many.side_effect = PermissionError(URL)
        with self.assertRaises(SessionError) as caught:
            automate.signed_endpoint(self.store)
        self.assertEqual(caught.exception.code, 'AUTOMATE_URL_UNAVAILABLE')
        self.assertNotIn('SYNTHETIC_SECRET', str(caught.exception))

    def test_cli_hidden_registration_saves_url_in_vault_without_activating(self):
        with patch('sys.argv', ['configure_automate', 'sas']), \
             patch.object(configure_automate, 'getpass', return_value=URL), \
             patch.object(configure_automate, 'JsonSecretStore', return_value=self.store), \
             patch('sys.stdout', new_callable=io.StringIO) as output:
            configure_automate.main()
        self.store.put_many.assert_called_once_with({automate.SIGNED_URL_REFERENCE: URL})
        self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())

    def test_invalid_cli_url_is_not_saved_or_printed(self):
        with patch('sys.argv', ['configure_automate', 'sas']), \
             patch.object(configure_automate, 'getpass', return_value=URL.replace('https:', 'http:')), \
             patch.object(configure_automate, 'JsonSecretStore', return_value=self.store), \
             patch('sys.stderr', new_callable=io.StringIO) as output, self.assertRaises(SystemExit):
            configure_automate.main()
        self.store.put_many.assert_not_called()
        self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())

    def test_probe_requires_the_test_flow_response(self):
        with patch.object(automate, 'JsonSecretStore', return_value=self.store), \
             patch.object(automate, '_post', return_value=(200, b'{"status":"TESTE_HTTP_OK"}')) as post:
            automate.probe_signed_endpoint()
            self.assertEqual(set(json.loads(post.call_args.args[1])), {'execution_id'})
        with patch.object(automate, 'JsonSecretStore', return_value=self.store), \
             patch.object(automate, '_post', return_value=(202, b'')), \
             self.assertLogs(automate.LOG, level='ERROR'), self.assertRaises(SessionError):
            automate.probe_signed_endpoint()

    def test_cli_refuses_to_fall_back_to_visible_input(self):
        with patch('sys.argv', ['configure_automate', 'sas']), \
             patch.object(configure_automate, 'getpass', side_effect=configure_automate.GetPassWarning()), \
             patch.object(configure_automate, 'JsonSecretStore', return_value=self.store), \
             patch('sys.stderr', new_callable=io.StringIO), self.assertRaises(SystemExit):
            configure_automate.main()
        self.store.put_many.assert_not_called()

    def test_http_redirects_are_refused(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.status = 202
        opener.open.return_value.__enter__.return_value.read.return_value = b''
        with patch('urllib.request.build_opener', return_value=opener) as build:
            automate._post(URL, b'{}', {'Content-Type': 'application/json'})
        handler = build.call_args.args[0]
        self.assertIsNone(handler.redirect_request(None, None, None, None, None, 'https://evil.example'))


if __name__ == '__main__':
    unittest.main()
