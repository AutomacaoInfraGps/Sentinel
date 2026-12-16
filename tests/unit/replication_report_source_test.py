from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_replication_report_source as audit
from services.replication_report_repository import ReplicationReportError
from tests.unit.replication_report_repository_test import sample


def raw(document):
    return json.dumps(document, ensure_ascii=False).encode('utf-8')


class ReplicationReportSourceTest(unittest.TestCase):
    def simulate(self, payload=None):
        payload = payload if payload is not None else sample()
        return audit.simulate(*(raw(payload[key]) if payload[key] is not None else None
                                for key in ('local', 'publica')))

    def test_local_selected_without_merging_sections_or_hiding_operational_errors(self):
        report = self.simulate()
        self.assertEqual(report['selecao_prevista_pela_regra_da_tela'], 'local')
        self.assertEqual(report['fontes']['local']['registros'], 2)
        self.assertEqual(report['fontes']['local']['controladores_distintos_por_nome_completo'], 1)
        self.assertEqual(report['fontes']['local']['erros_operacionais'], 1)
        self.assertEqual(report['fontes']['local']['publicacao'], 'sem_fuso')
        self.assertEqual(report['fontes']['publica']['publicacao'], 'com_fuso')
        self.assertFalse(report['saude_real_do_ad_validada'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_selection_keeps_total_precedence_and_local_tie_not_newest_timestamp(self):
        for total, expected in ((1, 'local'), (2, 'local'), (3, 'publica')):
            payload = sample()
            payload['publica']['controladores'] = total
            payload['publica']['timestamp'] = '2099-01-01T00:00:00Z'
            self.assertEqual(self.simulate(payload)['selecao_prevista_pela_regra_da_tela'], expected)

    def test_canonical_digest_preserves_array_order_types_and_operational_errors(self):
        baseline = self.simulate()['digest_carga']
        for change in (
                lambda p: p['local']['servidores'].reverse(),
                lambda p: p['local']['servidores'][1].update(parceiros=2),
                lambda p: p['local'].update(erros_operacionais=[]),
                lambda p: p.update(publica=None)):
            payload = deepcopy(sample())
            change(payload)
            self.assertNotEqual(self.simulate(payload)['digest_carga'], baseline)
        payload = {key: dict(reversed(list(value.items()))) for key, value in sample().items()}
        self.assertEqual(self.simulate(payload)['digest_carga'], baseline)

    def test_missing_one_source_is_explicit_but_null_empty_or_broken_file_is_not_absence(self):
        self.assertEqual(audit.simulate(None, raw(sample()['publica']))[
            'selecao_prevista_pela_regra_da_tela'], 'publica')
        for local in (b'null', b'', b'{}', b'{', b'[]', b'{"servidores":[],"servidores":[]}'):
            with self.subTest(raw=local), self.assertRaises(ReplicationReportError):
                audit.simulate(local, raw(sample()['publica']))
        with self.assertRaises(ReplicationReportError):
            audit.simulate(None, None)

    def test_bom_latin1_unicode_and_no_normalization(self):
        payload = sample()
        payload['publica']['detalhes']['controladores'][0]['nome'] = 'DC_\u00e9'
        encoded = json.dumps(payload['publica'], ensure_ascii=False)
        for data in (b'\xef\xbb\xbf' + encoded.encode(), encoded.encode('latin1')):
            self.assertEqual(audit.build_payload(raw(payload['local']), data), payload)

    def test_explicit_empty_list_is_preserved_not_synthesized_from_read_failure(self):
        report = audit.simulate(raw({'servidores': [], 'erros_operacionais': []}), None)
        self.assertEqual(report['fontes']['local']['registros'], 0)
        self.assertFalse(report['fontes']['publica']['presente'])

    def test_cli_does_not_connect_collect_or_modify_files(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ('local.json', 'public.json')]
            contents = [raw(sample()[key]) for key in ('local', 'publica')]
            for path, content in zip(paths, contents):
                path.write_bytes(content)
            output = io.StringIO()
            with patch('services.replication_report_repository._default_connection',
                       side_effect=AssertionError('No SQL')), redirect_stdout(output):
                code = audit.main(['--source', str(paths[0]), '--public-source', str(paths[1])])
            self.assertEqual(code, 0)
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertEqual([path.read_bytes() for path in paths], contents)
            self.assertEqual(len(list(Path(directory).iterdir())), 2)

    def test_changed_source_or_permission_error_is_sanitized_not_success(self):
        for values in ([b'broken', raw(sample()['publica'])],
                       [raw(sample()['local']), raw(sample()['publica']), b'changed']):
            with patch.object(audit, '_read', side_effect=values), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(audit.main([]), 1)
            self.assertNotIn('PRIVATE', output.getvalue())
        with patch.object(audit, '_read', side_effect=PermissionError('PRIVATE')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main([]), 1)
        self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
