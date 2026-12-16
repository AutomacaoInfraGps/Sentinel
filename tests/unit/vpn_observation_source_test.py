from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import ast
import io
import json
from pathlib import Path
import tempfile
from threading import Lock
import unittest
from unittest.mock import Mock, patch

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
    def test_actual_map_publication_preserves_all_173_records_and_517_presentation_fields(self):
        web = ast.parse((source.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        builder = next(node for node in web.body if isinstance(node, ast.FunctionDef)
                       and node.name == '_montar_dados_mapa_monitoramento')
        vpn_block = next(node for node in builder.body if isinstance(node, ast.Try)
                         and any(isinstance(child, ast.Name) and child.id == '_obter_vpns_operacionais'
                                 for child in ast.walk(node)))
        rows = [record(tunel='TUNNEL_' + str(index), status='up') for index in range(173)]
        namespace = {'datetime': datetime, 'regionais': {'REG_PRIVATE': {'codigo': 'REG_PRIVATE', 'vpns': []}},
                     'unmapped': {'vpns': []},
                     '_obter_vpns_operacionais': lambda: {'success': True, 'vpns': rows},
                     '_agrupar_vpns_por_regional': lambda data: {'vpns_por_regional': {
                         'REG_PRIVATE': {'tunels': data[:172]}, 'SEM_REGIONAL': {'tunels': data[172:]}}}}
        exec(compile(ast.Module([vpn_block], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        names = {'_mapa_device_key', '_mapa_device_snapshot', '_mapa_aplicar_timestamps_dispositivos'}
        nodes = [node for node in web.body if (isinstance(node, ast.FunctionDef) and node.name in names)
                 or (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and
                     target.id in {'_MAPA_DEVICE_GROUPS', '_MAPA_TEMPORAL_FIELDS'} for target in node.targets))]
        exec(compile(ast.Module(nodes, type_ignores=[]), 'web_config.py', 'exec'), namespace)
        mapped = {'regionais': list(namespace['regionais'].values()), 'unmapped': namespace['unmapped']}
        namespace['_mapa_aplicar_timestamps_dispositivos'](mapped, atualizado_em='2026-12-16T10:00:00')
        operational = ast.parse((source.ROOT / 'operational_state.py').read_text(encoding='utf-8'))
        names = {'_device_key', '_device_signature', 'publish_map_snapshot'}
        nodes = [node for node in operational.body if (isinstance(node, ast.FunctionDef) and node.name in names)
                 or (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and
                     target.id in {'DEVICE_GROUPS', '_VOLATILE_FIELDS'} for target in node.targets))]
        writer = {'Path': Path, 'STATE_FILE': source.ROOT / 'synthetic-state.json',
                  'deepcopy': deepcopy, '_lock': Lock(), '_now_iso': lambda: '2026-12-16T10:00:00',
                  'load_operational_state': lambda *args: {}, '_write_atomic': Mock(), '_publish_vpn_shadow': Mock()}
        exec(compile(ast.Module(nodes, type_ignores=[]), 'operational_state.py', 'exec'), writer)
        published = writer['publish_map_snapshot'](mapped)
        data = source.load(encode(published))
        before = deepcopy(data)
        report = source.simulate(data, now=NOW)
        self.assertEqual(report['vpns'], 173)
        self.assertEqual(report['campos_desconhecidos_registros'], 0)
        self.assertEqual(report['campos_apresentacao_mapa'], {'ip': 172, 'descricao': 173, 'ultima_atualizacao_mapa': 172})
        self.assertEqual(sum(report['campos_apresentacao_mapa'].values()), 517)
        self.assertEqual(report['sem_rotulo_regional'], 1)
        self.assertEqual(data, before)
        self.assertFalse(report['hora_legada_usada_como_data_de_coleta'])
        self.assertNotIn('PRIVATE', json.dumps(report))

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
                       {'ultima_atualizacao_mapa': 'only a label'}, {'ip': []}, {'descricao': {}},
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
