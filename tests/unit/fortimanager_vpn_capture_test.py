from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import capture_fortimanager_vpns as capture


def record(**changes):
    return {
        'device_namespace': 'fortimanager:PRIVATE-MANAGER:PRIVATE-ADOM',
        'device': 'PRIVATE-HUB', 'vdom': 'root', 'tunel': 'PRIVATE-TUNNEL',
        'regional': 'REG_A', 'interface': 'N/A', 'status': 'online',
        'coletado_em': '2026-12-04T12:00:00-03:00', 'ultima_verificacao': '12:00:00',
        'vpn_source': 'fortimanager_proxy', 'vdom_origem': 'consulta_fortimanager',
        'password': 'PRIVATE-SECRET', 'comentario': 'PRIVATE-COMMENT', **changes,
    }


def inputs(rows=None, regions=None):
    return (capture.encode({'groups': {'vpns': {'source': 'vpn_manual', 'records': rows or [record()]}}}),
            capture.encode({'regionais': regions if regions is not None else {'REG_A': {'senha': 'PRIVATE-SECRET'}}}))


def resign(payload):
    payload['sha256_projecao'] = capture.digest(capture.encode(payload['vpns']))
    payload['digest_carga'] = capture.digest(capture.encode({key: value for key, value in payload.items()
                                                          if key != 'digest_carga'}))


class FortiManagerVPNCaptureTest(unittest.TestCase):
    def test_preserves_status_and_collection_time_without_inventing_serial(self):
        payload = capture.capture(*inputs([record(), record(tunel='T2', status='offline')]))
        self.assertEqual([row['status'] for row in payload['vpns']], ['online', 'offline'])
        self.assertEqual(payload['vpns'][0]['coletado_em'], '2026-12-04T15:00:00+00:00')
        self.assertEqual(payload['vpns'][0]['ultima_verificacao'], '12:00:00')
        self.assertIsNone(payload['vpns'][0]['interface'])
        self.assertNotIn('firewall_serial', payload['vpns'][0])

    def test_unbound_and_unknown_regionals_remain_separate_and_not_inferred_from_name(self):
        payload = capture.capture(*inputs([record(tunel='REG_A', regional='SEM_REGIONAL'),
                                           record(tunel='T2', regional='A')]))
        self.assertEqual([row['codigo_regional'] for row in payload['vpns']], [None, None])
        self.assertEqual(capture.summary(payload)['vinculos'], {'ausente': 1, 'nao_encontrado': 1})

    def test_no_credentials_or_comments_in_frozen_projection_or_summary(self):
        payload = capture.capture(*inputs())
        raw = capture.encode(payload).decode()
        self.assertNotIn('PRIVATE-SECRET', raw)
        self.assertNotIn('PRIVATE-COMMENT', raw)
        summary = json.dumps(capture.summary(payload))
        self.assertNotIn('PRIVATE', summary)
        self.assertNotIn('REG_A', summary)
        self.assertFalse(capture.summary(payload)['serial_inferido'])

    def test_ssh_and_mixed_sources_are_rejected(self):
        for change in ({'vpn_source': 'fortigate_ssh'}, {'vdom_origem': 'resposta_equipamento'}):
            with self.subTest(change=change), self.assertRaises(capture.CaptureError):
                capture.capture(*inputs([record(), record(tunel='T2', **change)]))

    def test_namespaced_identity_cannot_be_replaced_with_ssh_or_empty_namespace(self):
        for namespace in ('fortigate_ssh:PRIVATE', 'fortimanager:', 'fortimanager:host:',
                          'fortimanager:user:password@host:root', ''):
            with self.subTest(namespace=namespace), self.assertRaises(capture.CaptureError):
                capture.capture(*inputs([record(device_namespace=namespace)]))

    def test_duplicate_identity_blocks_whole_capture(self):
        with self.assertRaises(capture.CaptureError):
            capture.capture(*inputs([record(), record()]))

    def test_multiple_devices_namespaces_or_collection_times_require_separate_review(self):
        for changes in ({'device': 'OTHER-HUB'}, {'device_namespace': 'fortimanager:other:ADOM'},
                        {'coletado_em': '2026-12-04T15:01:00Z'}):
            with self.subTest(changes=changes), self.assertRaises(capture.CaptureError):
                capture.capture(*inputs([record(), record(tunel='T2', **changes)]))

    def test_current_scope_requires_root_and_does_not_rewrite_other_vdoms(self):
        for vdom in ('global', 'unknown', 'OTHER', '', None):
            with self.subTest(vdom=vdom), self.assertRaises(capture.CaptureError):
                capture.capture(*inputs([record(vdom=vdom)]))

    def test_naive_or_time_only_collection_is_never_replaced_by_publication_time(self):
        for stamp in ('12:00:00', '2026-12-04T12:00:00', None, 'PRIVATE'):
            with self.subTest(stamp=stamp), self.assertRaises(capture.CaptureError):
                capture.capture(*inputs([record(coletado_em=stamp)]))

    def test_invalid_status_hour_and_control_characters_fail_without_value_disclosure(self):
        for change in ({'status': 'PRIVATE'}, {'ultima_verificacao': '25:00:00'},
                       {'tunel': 'PRIVATE\nTUNNEL'}, {'device': ' PRIVATE'}):
            with self.subTest(change=change), self.assertRaises(capture.CaptureError) as error:
                capture.capture(*inputs([record(**change)]))
            self.assertNotIn('PRIVATE', str(error.exception))

    def test_capture_roundtrip_and_tamper_detection(self):
        payload = capture.capture(*inputs())
        self.assertEqual(capture.validate(json.loads(capture.encode(payload))), payload)
        payload['vpns'][0]['status'] = 'offline'
        with self.assertRaises(capture.CaptureError):
            capture.validate(payload)

    def test_resigned_unknown_fields_and_false_bindings_are_rejected(self):
        original = capture.capture(*inputs())
        for mutation in ('top', 'row', 'binding'):
            payload = deepcopy(original)
            if mutation == 'top':
                payload['password'] = 'PRIVATE'
            elif mutation == 'row':
                payload['vpns'][0]['password'] = 'PRIVATE'
            else:
                payload['vpns'][0]['codigo_regional'] = 'REG_OTHER'
            resign(payload)
            with self.subTest(mutation=mutation), self.assertRaises(capture.CaptureError):
                capture.validate(payload)

    def test_missing_catalog_empty_records_and_unknown_publication_are_rejected(self):
        with self.assertRaises(capture.CaptureError):
            capture.capture(*inputs(regions={}))
        source, regions = inputs()
        source = json.loads(source)
        source['groups']['vpns']['records'] = []
        with self.assertRaises(capture.CaptureError):
            capture.capture(capture.encode(source), regions)
        source['groups']['vpns'] = {'records': [record()], 'source': 'PRIVATE'}
        with self.assertRaises(capture.CaptureError):
            capture.capture(capture.encode(source), regions)

    def test_cli_default_does_not_write_and_explicit_capture_never_overwrites(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'output').mkdir()
            source, regions = inputs()
            (root / 'output/sentinel_operational_state.json').write_bytes(source)
            (root / 'estrutura_regionais.json').write_bytes(regions)
            before = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob('*') if path.is_file()}
            with patch.object(capture, 'ROOT', root), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(capture.main([]), 0)
                self.assertNotIn('PRIVATE', output.getvalue())
                self.assertEqual(json.loads(output.getvalue())['modo'], 'simulacao_sem_postgresql')
            self.assertEqual(before, {str(path.relative_to(root)): path.read_bytes()
                                      for path in root.rglob('*') if path.is_file()})
            frozen = root / 'capture.json'
            with patch.object(capture, 'ROOT', root), patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(capture.main(['--capture', str(frozen)]), 0)
                self.assertEqual(capture.main(['--source', str(frozen)]), 0)
            previous = frozen.read_bytes()
            with patch.object(capture, 'ROOT', root), patch('sys.stderr', new_callable=io.StringIO) as error:
                self.assertEqual(capture.main(['--capture', str(frozen)]), 1)
                self.assertNotIn(str(frozen), error.getvalue())
            self.assertEqual(frozen.read_bytes(), previous)


if __name__ == '__main__':
    unittest.main()
