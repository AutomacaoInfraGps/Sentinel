from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.database import audit_server_observation_source as source

NOW = datetime.now(timezone.utc)
NAME = hashlib.sha256(b'192.0.2.10').hexdigest() + '.json'
SECOND = hashlib.sha256(b'192.0.2.20').hexdigest() + '.json'


def sample():
    stamp = (NOW - timedelta(seconds=10)).isoformat()
    return {'tentativa_em': stamp, 'status': 'online', 'tempo_resposta': 0.25,
            'ultima_verificacao': stamp, 'coletado_em': stamp, 'erro': None,
            'coleta_status_confirmada': True, 'coleta_status_origem': 'icmp_ping',
            'erro_coleta_codigo': None}


def encode(value):
    return json.dumps(value, ensure_ascii=True).encode()


class ServerObservationSourceTest(unittest.TestCase):
    def test_preserves_whole_evidence_and_only_prints_aggregates(self):
        payloads = {NAME: sample()}
        before = deepcopy(payloads)
        report = source.simulate(payloads, now=NOW)
        self.assertEqual(payloads, before)
        self.assertEqual(report['arquivos_observacao'], 1)
        self.assertEqual(report['tentativas'], {'confirmadas': 1})
        self.assertEqual(report['estados_das_tentativas_confirmadas'], {'online': 1})
        self.assertEqual(report['horarios_tentativa'], {'com_fuso': 1})
        for private in (NAME, '192.0.2.10'):
            self.assertNotIn(private, json.dumps(report))
        for field in ('postgresql_acessado', 'cadastro_regional_acessado', 'cofre_acessado',
                      'coletor_executado', 'equipamentos_consultados', 'hardware_consultado',
                      'arquivos_modificados', 'backend_alterado', 'snapshot_atomico_entre_arquivos'):
            self.assertFalse(report[field])

    def test_inconclusive_attempt_retains_previous_online_without_claiming_confirmation(self):
        previous = sample()
        previous.update(tentativa_em=NOW.isoformat(), coleta_status_confirmada=False,
                        coletado_em=None, erro='PRIVATE_LAST_ERROR', erro_coleta_codigo='erro_execucao_ping')
        report = source.simulate({NAME: previous}, now=NOW)
        self.assertEqual(report['tentativas'], {'inconclusivas': 1})
        self.assertEqual(report['estados_das_tentativas_confirmadas'], {})
        self.assertEqual(report['estados_anteriores_preservados_nos_inconclusivos'], {'online': 1})
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_first_inconclusive_attempt_has_no_invented_status_or_confirmed_date(self):
        first = {'tentativa_em': NOW.isoformat(), 'coleta_status_confirmada': False,
                 'coletado_em': None, 'coleta_status_origem': 'icmp_ping',
                 'erro_coleta_codigo': 'resposta_ping_nao_reconhecida'}
        report = source.simulate({NAME: first}, now=NOW)
        self.assertEqual(report['estados_anteriores_preservados_nos_inconclusivos'], {'sem_estado_anterior': 1})
        self.assertEqual(report['horarios_ultima_confirmacao'], {'ausente': 1})

    def test_digest_tracks_text_null_absence_and_observation_filename_without_exporting_it(self):
        initial = sample()
        first = source.simulate({NAME: initial}, now=NOW)['digest_carga']
        self.assertEqual(first, source.simulate({NAME: dict(reversed(list(initial.items())))}, now=NOW)['digest_carga'])
        for field, value in (('erro', 'PRIVATE'), ('tempo_resposta', 1)):
            changed = dict(initial, **{field: value})
            self.assertNotEqual(first, source.simulate({NAME: changed}, now=NOW)['digest_carga'])
        changed = dict(initial)
        del changed['erro']
        self.assertNotEqual(first, source.simulate({NAME: changed}, now=NOW)['digest_carga'])
        self.assertNotEqual(first, source.simulate({SECOND: initial}, now=NOW)['digest_carga'])

    def test_invalid_evidence_and_unknown_fields_are_rejected_without_inference(self):
        for field, value in (('tentativa_em', '2026-12-16T09:00:00'),
                             ('tentativa_em', (NOW + timedelta(seconds=10)).isoformat()),
                             ('coleta_status_confirmada', 1), ('coleta_status_origem', 'ssh'),
                             ('tempo_resposta', True), ('tempo_resposta', float('inf')),
                             ('status', 'warning'), ('coletado_em', None),
                             ('erro_coleta_codigo', 'PRIVATE_UNKNOWN_CODE'), ('erro', {'senha': 'PRIVATE'}),
                             ('PRIVATE_FIELD', 'PRIVATE_SECRET')):
            payload = sample()
            payload[field] = value
            with self.subTest(field=field), self.assertRaises((ValueError, TypeError)):
                source.simulate({NAME: payload}, now=NOW)

    def test_bad_json_duplicates_nonfinite_and_size_limits(self):
        for raw in (b'', b'[]', b'{"status":1,"status":2}', b'{"tempo_resposta":NaN}',
                    b'\xff', b' ' * (source.MAX_FILE_BYTES + 1)):
            with self.assertRaises((ValueError, UnicodeError)):
                source.load(raw)
        with self.assertRaises(ValueError):
            source.simulate({}, now=NOW)
        self.assertEqual(source.simulate({}, now=NOW, allow_empty=True)['arquivos_observacao'], 0)

    def test_cli_reads_only_observations_and_never_loads_control_or_catalog(self):
        with tempfile.TemporaryDirectory(dir=source.ROOT) as directory:
            root = Path(directory)
            (root / NAME).write_bytes(encode(sample()))
            (root / '_monitor_status.json').write_text('PRIVATE_INVALID_CONTROL')
            (root / '_monitor.lock').write_text('PRIVATE_LOCK')
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(source.main(['--directory', directory]), 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report['arquivos_observacao'], 1)
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertEqual((root / '_monitor_status.json').read_text(), 'PRIVATE_INVALID_CONTROL')

    def test_changed_file_or_added_file_prevents_confirming_digest(self):
        with tempfile.TemporaryDirectory(dir=source.ROOT) as directory:
            root = Path(directory)
            path = root / NAME
            path.write_bytes(encode(sample()))
            for effect in ([encode(sample()), b'{}'], [PermissionError('PRIVATE_PATH')]):
                output = io.StringIO()
                with patch.object(source, '_read', side_effect=effect), redirect_stdout(output):
                    self.assertEqual(source.main(['--directory', directory]), 1)
                self.assertNotIn('digest_carga', json.loads(output.getvalue()))
                self.assertNotIn('PRIVATE', output.getvalue())
            with patch.object(source, '_files', side_effect=[[path], [path, root / SECOND]]), redirect_stdout(io.StringIO()):
                self.assertEqual(source.main(['--directory', directory]), 1)

    def test_unknown_field_is_counted_without_exporting_name_or_digest(self):
        with tempfile.TemporaryDirectory(dir=source.ROOT) as directory:
            payload = sample()
            payload['PRIVATE_FIELD'] = 'PRIVATE_SECRET'
            (Path(directory) / NAME).write_bytes(encode(payload))
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(source.main(['--directory', directory]), 1)
            report = json.loads(output.getvalue())
            self.assertEqual(report['campos_desconhecidos'], 1)
            self.assertNotIn('digest_carga', report)
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_redirected_file_or_directory_is_refused_without_following_it(self):
        for mode in (stat.S_IFREG, stat.S_IFDIR):
            path = Mock()
            path.lstat.return_value = SimpleNamespace(st_mode=mode,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            with self.assertRaises(ValueError):
                source._plain_path(path)

    def test_file_count_and_total_read_limit_block_confirmation(self):
        with tempfile.TemporaryDirectory(dir=source.ROOT) as directory:
            (Path(directory) / NAME).write_bytes(encode(sample()))
            for field in ('MAX_FILES', 'MAX_TOTAL_BYTES'):
                output = io.StringIO()
                with patch.object(source, field, 0), redirect_stdout(output):
                    self.assertEqual(source.main(['--directory', directory]), 1)
                self.assertNotIn('digest_carga', json.loads(output.getvalue()))
