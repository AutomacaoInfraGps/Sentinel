from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import audit_server_observation_bindings as bindings
from tests.unit.server_observation_source_test import sample


TARGETS = [('REG_TEST', 'PRIVATE_SERVER', '192.0.2.10')]
NAME = hashlib.sha256(b'192.0.2.10').hexdigest() + '.json'
EXTRA = hashlib.sha256(b'192.0.2.20').hexdigest() + '.json'


class ServerObservationBindingsTest(unittest.TestCase):
    def directory(self):
        temporary = tempfile.TemporaryDirectory(dir=bindings.ROOT)
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def test_matches_current_targets_and_preserves_unmatched_files_without_exposing_identity(self):
        directory = self.directory()
        raw = json.dumps(sample()).encode()
        for name in (NAME, EXTRA):
            (directory / name).write_bytes(raw)
        capture = Mock(return_value=(4, TARGETS))
        report = bindings.audit(directory, capture=capture)
        self.assertTrue(report['conferencia_confirmada'])
        self.assertEqual(capture.call_count, 2)
        self.assertEqual(report['revisao_cadastro_sql'], 4)
        self.assertEqual(report['alvos_com_observacao'], 1)
        self.assertEqual(report['arquivos_fora_dos_alvos_ativos'], 1)
        self.assertEqual(report['estados_confirmados_dos_alvos'], {'online': 1})
        for private in ('PRIVATE', 'REG_TEST', '192.0.2', NAME, EXTRA):
            self.assertNotIn(private, json.dumps(report))
        for name in (NAME, EXTRA):
            self.assertEqual((directory / name).read_bytes(), raw)
        self.assertFalse(report['cadastro_json_lido'])
        self.assertFalse(report['snapshot_atomico_entre_arquivos_e_sql'])

    def test_missing_and_first_inconclusive_are_not_offline(self):
        inconclusive = sample()
        inconclusive.update(coleta_status_confirmada=False, coletado_em=None)
        before = deepcopy(inconclusive)
        report = bindings.reconcile(TARGETS + [('REG_TEST', 'OTHER', '192.0.2.30')],
                                    {NAME: inconclusive})
        self.assertEqual(report['alvos_sem_observacao'], 1)
        self.assertEqual(report['tentativas_inconclusivas_dos_alvos'], 1)
        self.assertEqual(report['estados_confirmados_dos_alvos'], {})
        self.assertFalse(report['todos_alvos_com_observacao'])
        self.assertEqual(inconclusive, before)

    def test_shared_ip_or_duplicate_identity_blocks_instead_of_choosing_a_binding(self):
        for servers in ([{'id': 'A', 'ip': '192.0.2.10'}, {'id': 'B', 'ip': '192.0.2.10'}],
                        [{'id': 'A', 'ip': '192.0.2.10'}, {'id': 'a', 'ip': '192.0.2.20'}]):
            with self.subTest(servers=servers), self.assertRaises(ValueError):
                bindings._targets({'regionais': {'REG_TEST': {'servidores': servers}}})

    def test_inactive_target_is_not_counted_as_missing(self):
        targets = bindings._targets({'regionais': {'REG_TEST': {'servidores': [
            {'id': 'ACTIVE', 'ip': '192.0.2.10'},
            {'id': 'INACTIVE', 'ip': '192.0.2.20', 'ativo': False}]}}})
        self.assertEqual(len(targets), 1)
        report = bindings.reconcile(targets, {NAME: sample(), EXTRA: sample()})
        self.assertEqual(report['arquivos_fora_dos_alvos_ativos'], 1)
        self.assertEqual(report['alvos_sem_observacao'], 0)

    def test_catalog_changes_or_sql_errors_never_confirm_a_digest(self):
        directory = self.directory()
        (directory / NAME).write_text(json.dumps(sample()), encoding='utf-8')
        for effects in ([(1, TARGETS), (2, TARGETS)],
                        [RuntimeError('PRIVATE_DATABASE_ERROR')],
                        [(1, TARGETS), RuntimeError('PRIVATE_DATABASE_ERROR')]):
            report = bindings.audit(directory, capture=Mock(side_effect=effects))
            self.assertFalse(report['conferencia_confirmada'])
            self.assertNotIn('digest_carga', report)
            self.assertNotIn('PRIVATE', json.dumps(report))

    def test_native_change_or_invalid_evidence_never_confirms(self):
        directory = self.directory()
        original = json.dumps(sample()).encode()
        (directory / NAME).write_bytes(original)
        with patch.object(bindings.source, '_read', side_effect=[original, b'changed']):
            report = bindings.audit(directory, capture=lambda: (1, TARGETS))
        self.assertEqual(report['etapa'], 'estabilidade_observacoes')
        self.assertFalse(report['conferencia_confirmada'])
        invalid = sample()
        invalid['coleta_status_confirmada'] = 'true'
        (directory / NAME).write_text(json.dumps(invalid), encoding='utf-8')
        report = bindings.audit(directory, capture=lambda: (1, TARGETS))
        self.assertFalse(report['conferencia_confirmada'])
        self.assertNotIn('digest_carga', report)

    def test_empty_native_directory_reports_all_targets_missing_without_inventing_observations(self):
        report = bindings.audit(self.directory(), capture=lambda: (1, TARGETS))
        self.assertTrue(report['conferencia_confirmada'])
        self.assertEqual(report['arquivos_observacao'], 0)
        self.assertEqual(report['alvos_sem_observacao'], 1)
        self.assertFalse(report['todos_alvos_com_observacao'])

    def test_command_requires_explicit_sql_option_and_never_dumps_errors(self):
        with patch.object(bindings, 'audit') as audit, redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit), patch('sys.stderr', io.StringIO()):
                bindings.main([])
            audit.assert_not_called()
            audit.return_value = {'conferencia_confirmada': False}
            self.assertEqual(bindings.main(['--check-database']), 1)
