"""Synthetic audit tests; no production files, collectors, SQL or credentials."""
import copy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_server_connectivity_sources as audit


NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def observation(status='online', age=10):
    stamp = (NOW - timedelta(seconds=age)).isoformat()
    return dict(status=status, tempo_resposta=0.1, tentativa_em=stamp, coletado_em=stamp,
                ultima_verificacao=stamp, coleta_status_confirmada=True,
                coleta_status_origem='icmp_ping')


class ConnectivityAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / 'output' / 'server_connectivity'
        self.cache.mkdir(parents=True)
        self.catalog = {'regionais': {'REG_TEST': {'servidores': [
            dict(id='private-id', nome='private-name', ip='192.0.2.10', senha='private-secret'),
            dict(id='another-id', ip='192.0.2.11')]}}}
        self.write_catalog()

    def write_catalog(self):
        (self.root / 'estrutura_regionais.json').write_text(json.dumps(self.catalog), encoding='utf-8')

    def write_observation(self, address, data):
        path = self.cache / (sha256(address.encode('ascii')).hexdigest() + '.json')
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def run_audit(self):
        return audit.audit_sources(self.root, now=NOW)

    def observations(self, result):
        return result['fontes']['observacoes_compartilhadas']

    def test_online_offline_with_freshness_and_duration(self):
        self.write_observation('192.0.2.10', observation())
        self.write_observation('192.0.2.11', observation('offline', age=400))
        result = self.observations(self.run_audit())
        self.assertEqual(result['resultados_da_ultima_tentativa_valida'], {'online': 1, 'offline': 1})
        self.assertEqual(result['frescor']['confirmacao_acima_300s'], 1)
        self.assertEqual(result['duracao_verificacao_confirmada_segundos']['amostras'], 2)

    def test_inconclusive_preserves_old_status_without_counting_as_offline(self):
        data = observation('offline', age=400)
        data.update(tentativa_em=(NOW - timedelta(seconds=10)).isoformat(),
                    coletado_em=None, coleta_status_confirmada=False,
                    erro_coleta_codigo='erro_execucao_ping')
        self.write_observation('192.0.2.10', data)
        result = self.observations(self.run_audit())
        self.assertEqual(result['resultados_da_ultima_tentativa_valida'], {'inconclusivo': 1})
        self.assertEqual(result['status_anterior_preservado_em_inconclusivos'], {'offline': 1})
        self.assertEqual(result['duracao_verificacao_confirmada_segundos']['amostras'], 0)

    def test_first_inconclusive_without_old_status_is_valid(self):
        data = dict(tentativa_em=(NOW - timedelta(seconds=10)).isoformat(),
                    coletado_em=None, coleta_status_confirmada=False,
                    coleta_status_origem='icmp_ping', erro_coleta_codigo='resposta_ping_nao_reconhecida')
        self.assertEqual(audit.observation_problems(data, NOW), [])

    def test_invalid_evidence_does_not_become_confirmed_status(self):
        changes = [dict(tentativa_em=NOW.replace(tzinfo=None).isoformat()),
                   dict(tentativa_em=(NOW + timedelta(seconds=1)).isoformat()),
                   dict(coleta_status_confirmada='true'), dict(coleta_status_origem='other'),
                   dict(coletado_em=None), dict(status='unknown'), dict(tempo_resposta=True),
                   dict(tempo_resposta=float('nan')), dict(tempo_resposta=float('inf')),
                   dict(tempo_resposta=-1), dict(ultima_verificacao=NOW.isoformat())]
        for change in changes:
            with self.subTest(change=change):
                data = {**observation(), **change}
                self.assertTrue(audit.observation_problems(data, NOW))
                self.write_observation('192.0.2.10', data)
                self.assertEqual(self.observations(self.run_audit())['resultados_da_ultima_tentativa_valida'], {})

    def test_shared_ip_does_not_merge_regional_identities(self):
        self.catalog['regionais']['REG_OTHER'] = {'servidores': [dict(id='private-id', ip='192.0.2.10')]}
        self.catalog['regionais']['REG_TEST']['servidores'][1]['ativo'] = False
        self.write_catalog()
        counts = self.run_audit()['fontes']['cadastro_regional']['contagens']
        self.assertEqual(counts['ips_alvo_do_monitor'], 1)
        self.assertEqual(counts['ips_compartilhados_por_varios_registros'], 1)
        self.assertEqual(counts['ips_presentes_em_varias_regionais'], 1)
        self.assertEqual(counts['identidades_regional_id_repetidas'], 0)

    def test_missing_duplicate_and_out_of_scope_files(self):
        self.write_observation('192.0.2.99', observation())
        path = self.write_observation('192.0.2.10', {})
        path.write_text('{"status":"online","status":"offline"}', encoding='utf-8')
        result = self.observations(self.run_audit())
        self.assertEqual(result['por_situacao_leitura']['ausente'], 1)
        self.assertEqual(result['por_situacao_leitura']['leitura_ou_estrutura_invalida'], 1)
        self.assertEqual(result['arquivos_hash_fora_dos_alvos_atuais'], 1)

    def test_privacy_no_mutation_network_or_subprocess(self):
        data = observation()
        data.update(erro='private-error', password='private-secret')
        self.write_observation('192.0.2.10', data)
        files = list(self.root.rglob('*.json'))
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files}
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
             patch('subprocess.run', side_effect=AssertionError('process forbidden')):
            result = self.run_audit()
        rendered = json.dumps(result, allow_nan=False)
        for value in ('private-id', 'private-name', 'private-secret', 'private-error', '192.0.2.10', 'REG_TEST'):
            self.assertNotIn(value, rendered)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files})
        self.assertFalse(result['postgresql_acessado'])
        self.assertFalse(result['cofre_acessado'])
        self.assertFalse(result['estabilidade_durante_auditoria']['snapshot_atomico'])

    def test_missing_catalog_does_not_read_unbound_observation(self):
        (self.root / 'estrutura_regionais.json').unlink()
        self.write_observation('192.0.2.10', observation())
        result = self.run_audit()
        self.assertEqual(result['fontes']['cadastro_regional']['situacao'], 'ausente')
        self.assertEqual(self.observations(result)['alvos_esperados'], 0)
        self.assertFalse(self.observations(result)['cadastro_com_estrutura_valida'])

    def test_monitor_counts_are_whitelisted_and_not_individual_evidence(self):
        (self.cache / '_monitor_status.json').write_text(json.dumps(dict(
            modo='concluido', automatico=True, alvos=2, concluidos=2, confirmados=2,
            inconclusivos=0, duracao_segundos=9.7, private='private-secret',
            iniciado_em_utc=(NOW - timedelta(seconds=20)).isoformat(),
            concluido_em_utc=(NOW - timedelta(seconds=10)).isoformat())), encoding='utf-8')
        result = self.run_audit()
        self.assertEqual(result['fontes']['monitor']['confirmados'], 2)
        self.assertEqual(self.observations(result)['resultados_da_ultima_tentativa_valida'], {})
        self.assertTrue(result['estabilidade_durante_auditoria']['marcador_monitor_inalterado'])

    def test_file_changed_while_read_is_reported(self):
        self.write_observation('192.0.2.10', observation())
        original = audit._read_source
        calls = 0

        def changing(path):
            nonlocal calls
            payload, info = original(path)
            if path.name == 'estrutura_regionais.json':
                calls += 1
                if calls == 2:
                    info = {**info, 'sha256_arquivo': 'changed'}
            return payload, info

        with patch.object(audit, '_read_source', side_effect=changing):
            result = self.run_audit()
        self.assertFalse(result['estabilidade_durante_auditoria']['cadastro_inalterado'])

    def test_validation_does_not_mutate_payload(self):
        data = observation()
        before = copy.deepcopy(data)
        self.assertEqual(audit.observation_problems(data, NOW), [])
        self.assertEqual(data, before)


if __name__ == '__main__':
    unittest.main()
