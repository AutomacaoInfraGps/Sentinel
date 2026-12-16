from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_vpn_observation_source as source

NOW = datetime.now(timezone.utc)


def record(**changes):
    return {'device_namespace': 'fortimanager:PRIVATE_HOST:PRIVATE_ADOM',
            'device': 'PRIVATE_DEVICE', 'vdom': 'root', 'tunel': 'PRIVATE_TUNNEL',
            'nome': 'PRIVATE_DISPLAY', 'regional': 'REG_PRIVATE', 'status': 'online',
            'interface': 'N/A', 'coletado_em': (NOW - timedelta(seconds=30)).isoformat(),
            'ultima_verificacao': '11:12:13', 'vpn_source': 'fortimanager_proxy',
            'vdom_origem': 'consulta_fortimanager', 'comentario': 'PRIVATE_COMMENT\r\nsegunda linha',
            'updated_at': '2026-12-16T10:00:00', 'changed_at': '2026-12-15T10:00:00',
            'vinculo_regional_origem': 'tunel', **changes}


def group(records=None):
    return {'source': 'vpn_manual', 'updated_at': '2026-12-16T10:00:00',
            'records': [record()] if records is None else records}


def encode(value):
    return json.dumps(value, ensure_ascii=True).encode()


def state(vpns=None, other=None):
    return {'version': 1, 'groups': {'vpns': group() if vpns is None else vpns,
            'servidores': {'records': [other or {'password': 'PRIVATE_SECRET'}]}}}


class VPNObservationSourceTest(unittest.TestCase):
    def test_whole_group_and_declared_dates_are_preserved_without_identity_or_comment_exports(self):
        data = group()
        before = deepcopy(data)
        report = source.simulate(data, now=NOW)
        self.assertEqual(data, before)
        self.assertEqual(report['vpns'], 1)
        self.assertEqual(report['por_status_declarado'], {'online': 1})
        self.assertEqual(report['coletado_em_por_formato'], {'com_fuso': 1})
        self.assertEqual(report['ultima_verificacao_por_formato'], {'somente_hora_sem_data': 1})
        self.assertEqual(report['publicacao_grupo'], 'sem_fuso')
        self.assertEqual(report['com_comentario'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        for flag in ('postgresql_acessado', 'cofre_acessado', 'aplicativo_importado',
                     'arquivos_modificados', 'coletor_executado', 'equipamentos_consultados',
                     'backend_alterado', 'outros_grupos_incluidos_no_digest', 'datas_convertidas_ou_inferidas'):
            self.assertFalse(report[flag])

    def test_digest_excludes_other_groups_but_preserves_comments_order_and_absence(self):
        one = source.load(encode(state(other={'secret': 'ONE'})))
        two = source.load(encode(state(other={'secret': 'TWO'})))
        digest = source.simulate(one, now=NOW)['digest_carga']
        self.assertEqual(digest, source.simulate(two, now=NOW)['digest_carga'])
        for mutation in ({'comentario': 'different'}, {'regional': None}, {'status': 'offline'}):
            self.assertNotEqual(digest, source.simulate(group([record(**mutation)]), now=NOW)['digest_carga'])
        multiple = group([record(), record(tunel='SECOND')])
        reverse = deepcopy(multiple)
        reverse['records'].reverse()
        self.assertNotEqual(source.simulate(multiple, now=NOW)['digest_carga'], source.simulate(reverse, now=NOW)['digest_carga'])

    def test_same_tunnel_in_different_devices_or_vdoms_is_not_merged(self):
        data = group([record(), record(device='OTHER'), record(vdom='another')])
        report = source.simulate(data, now=NOW)
        self.assertEqual(report['vpns'], 3)
        self.assertEqual(report['contextos_namespace_dispositivo_vdom'], 3)
        self.assertEqual(report['nomes_tunel_repetidos'], 1)
        self.assertEqual(report['identidades_compostas_repetidas'], 0)
        with self.assertRaises(ValueError):
            source.simulate(group([record(), record()]), now=NOW)

    def test_empty_requires_explicit_option_and_stays_empty(self):
        with self.assertRaises(ValueError):
            source.simulate(group([]), now=NOW)
        self.assertEqual(source.simulate(group([]), now=NOW, allow_empty=True)['vpns'], 0)

    def test_unknown_secret_fields_wrong_types_sources_and_dates_block_digest(self):
        for change in ({'password': 'PRIVATE_SECRET'}, {'coletado_em': '12:00:00'},
                       {'coletado_em': (NOW + timedelta(days=1)).isoformat()},
                       {'device': None}, {'vdom': 'bad\nvalue'}, {'status': 'up'},
                       {'vpn_source': 'fortigate_ssh'}, {'vdom_origem': None},
                       {'comentario': []}, {'updated_at': 'only a label'},
                       {'device_namespace': 'fortimanager:USER@HOST:root'}):
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                source.simulate(group([record(**change)]), now=NOW)
        with self.assertRaises(ValueError):
            source.simulate({**group(), 'source': {}}, now=NOW)

    def test_load_rejects_ambiguous_nonfinite_or_oversized_json_and_missing_group(self):
        for raw in (b'{"version":1,"version":1}', b'{"version":NaN}', b'{}',
                    encode({'version': True, 'groups': {'vpns': group()}}), encode({'version': 1, 'groups': {}})):
            with self.assertRaises(ValueError):
                source.load(raw)
        with patch.object(source, 'MAX_BYTES', 10), self.assertRaises(ValueError):
            source.load(encode(state()))
        with patch.object(source, 'MAX_RECORDS', 0), self.assertRaises(ValueError):
            source.load(encode(state()))

    def main(self, states):
        output = io.StringIO()
        with patch.object(source, 'read', side_effect=states), redirect_stdout(output):
            status = source.main([])
        self.assertNotIn('PRIVATE', output.getvalue())
        return status, json.loads(output.getvalue())

    def test_other_group_update_during_read_does_not_invalidate_vpn_group(self):
        status, report = self.main([encode(state(other={'value': 1})), encode(state(other={'value': 2}))])
        self.assertEqual(status, 0)
        self.assertTrue(report['validacao_completa_confirmada'])

    def test_changed_vpn_group_or_read_error_is_sanitized_and_has_no_digest(self):
        status, report = self.main([encode(state()), encode(state(group([record(status='offline')])))])
        self.assertEqual(status, 1)
        self.assertEqual(report['etapa'], 'estabilidade_grupo_vpns')
        self.assertNotIn('digest_carga', report)
        status, report = self.main([PermissionError('PRIVATE_FILE_ERROR')])
        self.assertEqual(status, 1)
        self.assertNotIn('digest_carga', report)

    def test_reads_native_file_without_modifying_shared_state_and_rejects_redirection(self):
        with tempfile.TemporaryDirectory(dir=source.ROOT) as directory:
            path = Path(directory) / 'state.json'
            raw = encode(state())
            path.write_bytes(raw)
            self.assertEqual(source.read(path), raw)
            self.assertEqual(path.read_bytes(), raw)
            with patch.object(Path, 'lstat', return_value=type('Info', (), {
                    'st_mode': 0o120777, 'st_file_attributes': 0})()), self.assertRaises(ValueError):
                source.read(path)
