import ast
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_unifi_observation_source as source
from services.unifi_ap_collection import ap_collection_evidence
from services.unifi_radio_collection import ap_radio_evidence
from services.unifi_wlan_collection import configured_wlan_catalog
from services.unifi_networks import sanitize_site_wifi_networks

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime.now(timezone.utc)


def encode(value):
    return json.dumps(value, ensure_ascii=True).encode()


def sample():
    """Evaluate the actual producer's AP, site and root dictionaries with synthetic inputs."""
    tree = ast.parse((ROOT / 'UniFi.py').read_text(encoding='utf-8-sig'))
    assignments = {name: next(node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets))
        for name in ('site_data', 'json_data')}
    ap_dict = next(node.args[0] for node in ast.walk(tree) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute) and node.func.attr == 'append'
        and isinstance(node.func.value, ast.Name) and node.func.value.id == 'all_aps')
    at = (NOW - timedelta(minutes=1)).isoformat()
    raw_ap = {'name': 'PRIVATE_AP', 'ip': '192.0.2.3', 'mac': '02:00:00:00:00:01',
        'model': 'U6_TEST', 'version': 'TEST', 'state': 1, 'num_sta': 3, 'uptime': 40,
        'radio_table': [{'name': 'wifi0', 'radio': 'na', 'channel': 36}],
        'radio_table_stats': [{'name': 'wifi0', 'radio': 'na', 'channel': 36,
            'cu_total': 10, 'cu_self_tx': 3, 'cu_self_rx': 4, 'tx_retries_pct': 2}]}
    wlans = [{'_id': 'wlan_1', 'name': 'PRIVATE_SSID', 'networkconf_id': 'net_1',
              'enabled': True, 'wlan_bands': ['5g'], 'x_passphrase': 'PRIVATE_SECRET'}]
    configured = configured_wlan_catalog(wlans, {'origem': 'configuracao_unifi', 'coletado_em': at})
    presentation = sanitize_site_wifi_networks(wlans, [], [])
    namespace = {'ap': raw_ap, 'site_id': 'site_1', 'site_desc': 'PRIVATE_SITE',
        'collected_at': at, 'aps': [raw_ap], 'redes_wifi': presentation, 'wlan_catalog': configured,
        'status_ap': 'online', 'nome_modelo_unifi': lambda code: code,
        'ap_collection_evidence': ap_collection_evidence, 'ap_radio_evidence': ap_radio_evidence}
    def evaluate(node):
        return eval(compile(ast.Expression(node), 'UniFi.py', 'eval'), namespace)
    native_ap, site = evaluate(ap_dict), evaluate(assignments['site_data'])
    namespace.update(total_aps=1, aps_online=1, total_clientes=3,
        interferencia_por_site={}, controller_host='192.0.2.15', controller_port=8443,
        sites_data=[site], all_aps=[native_ap])
    result = evaluate(assignments['json_data'])
    result['timestamp'] = at
    return result


class UniFiObservationSourceTest(unittest.TestCase):
    def test_actual_collector_payload_preserves_aps_radio_and_wlan_fields_without_secrets(self):
        payload = sample()
        before = deepcopy(payload)
        result = source.simulate(payload, now=NOW)
        self.assertEqual(result['aps'], 1)
        self.assertEqual(result['sites'], 1)
        self.assertEqual(result['configuracoes_radio'], 1)
        self.assertEqual(result['estatisticas_radio'], 1)
        self.assertEqual(result['wlans_configuradas'], 1)
        self.assertEqual(result['redes_wifi_de_apresentacao'], 1)
        self.assertTrue(result['validacao_completa_confirmada'])
        self.assertEqual(payload, before)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertNotIn('PRIVATE_SECRET', json.dumps(payload))
        self.assertFalse(result['datas_convertidas_ou_inferidas'])

    def test_duplicate_mac_or_site_identity_and_unsupported_fields_block_digest(self):
        for mutation in (
            lambda data: data['aps'].append(deepcopy(data['aps'][0])),
            lambda data: data['sites'].append(deepcopy(data['sites'][0])),
            lambda data: data['aps'][0].update(PRIVATE_UNKNOWN='PRIVATE_SECRET'),
            lambda data: data['sites'][0]['redes_wifi'][0].update(psk='PRIVATE_SECRET'),
            lambda data: data['sites'][0]['wlans_configuradas'][0].update(password='PRIVATE_SECRET'),
            lambda data: data['controller'].update(token='PRIVATE_SECRET'),
            lambda data: data.update(PRIVATE_UNKNOWN='PRIVATE_SECRET')):
            payload = sample()
            mutation(payload)
            with self.assertRaises(ValueError):
                source.simulate(payload, now=NOW)

    def test_same_wlan_name_in_distinct_sites_is_preserved_without_ssid_deduplication(self):
        payload = sample()
        site = deepcopy(payload['sites'][0])
        site['id'] = 'site_2'
        site['total_aps'] = 0
        payload['sites'].append(site)
        result = source.simulate(payload, now=NOW)
        self.assertEqual(result['wlans_configuradas'], 2)
        self.assertEqual(result['redes_wifi_de_apresentacao'], 2)
        self.assertEqual(payload['sites'][0]['wlans_configuradas'], payload['sites'][1]['wlans_configuradas'])

    def test_rf_identity_and_receipt_must_match_but_receipt_is_not_measurement(self):
        for mutation in (
            lambda data: data['aps'][0]['radios_nativos'].update(mac='02:00:00:00:00:02'),
            lambda data: data['aps'][0]['radios_nativos'].update(site_id='wrong_site'),
            lambda data: data['aps'][0]['radios_nativos'].update(medido_em=NOW.isoformat()),
            lambda data: data['aps'][0]['radios_nativos'].update(recebido_em=(NOW + timedelta(hours=1)).isoformat())):
            payload = sample()
            mutation(payload)
            with self.assertRaises(ValueError):
                source.simulate(payload, now=NOW)
        payload = sample()
        self.assertIsNone(payload['aps'][0]['radios_nativos']['medido_em'])
        self.assertTrue(source.simulate(payload, now=NOW)['saude_real_ou_medicao_rf_validadas'] is False)

    def test_legacy_missing_evidence_is_not_invented_or_treated_as_collection(self):
        payload = sample()
        for key in ('site_id', 'coletado_em', 'coleta_status_confirmada', 'radios_nativos'):
            payload['aps'][0].pop(key)
        result = source.simulate(payload, now=NOW)
        self.assertEqual(result['coletas_aps_por_formato'], {'ausente': 1})
        self.assertEqual(result['aps_com_radios_nativos'], 0)
        self.assertTrue(result['ausencia_nao_comprova_exclusao_ou_offline'])

    def test_malformed_json_nonfinite_and_unconfirmed_configured_wlan_are_refused(self):
        for raw in (b'{"aps":[],"aps":[]}', b'{"x":NaN}', b'[]', b'{}' * 2):
            with self.assertRaises(ValueError):
                source.load(raw)
        payload = sample()
        payload['sites'][0]['coleta_wlans_confirmada'] = False
        with self.assertRaises(ValueError):
            source.simulate(payload, now=NOW)

    def test_cli_reads_twice_sanitizes_errors_and_writes_nothing(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / 'unifi.json'
            path.write_bytes(encode(sample()))
            before = path.read_bytes()
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(source.main(['--source', str(path)]), 0)
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertEqual(before, path.read_bytes())
            changed = sample()
            changed['timestamp'] = '2026-12-01T12:00:00'
            with patch.object(source, 'read', side_effect=[before, encode(changed)]), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(source.main(['--source', str(path)]), 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result['etapa'], 'estabilidade_snapshot_unifi')
            self.assertNotIn('digest_carga', result)
            self.assertEqual(list(Path(directory).iterdir()), [path])


if __name__ == '__main__':
    unittest.main()
