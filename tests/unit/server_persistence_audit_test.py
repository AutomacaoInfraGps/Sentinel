import json
from pathlib import Path
import tempfile
import unittest

from scripts.database import audit_server_persistence as audit


class ServerPersistenceAuditTest(unittest.TestCase):
    def test_real_source_contracts(self):
        report = audit.audit()
        self.assertTrue(report['todos_contratos_localizados'], report)
        self.assertFalse(report['backend_alterado'])

    def test_source_is_parsed_not_executed(self):
        raw = b'raise RuntimeError("do not execute")\ndef save():\n    json.dump(data, stream)\n'
        result = audit.analyze_source(raw, {'save': ('json.dump',)})
        self.assertTrue(result[0]['contrato_localizado'])

    def test_comments_strings_and_nested_functions_do_not_count(self):
        raw = b'''def save():
    # json.dump(data, stream)
    text = "json.dump(data, stream)"
    def nested():
        json.dump(data, stream)
    callback = lambda: json.dump(data, stream)
'''
        result = audit.analyze_source(raw, {'save': ('json.dump',)})
        self.assertEqual(result[0]['chamadas_esperadas_ausentes'], ['json.dump'])

    def test_missing_function_is_not_success(self):
        result = audit.analyze_source(b'def unrelated(): pass', {'save': ()})
        self.assertFalse(result[0]['contrato_localizado'])
        self.assertFalse(result[0]['definicao_presente'])

    def test_class_methods_and_bom(self):
        raw = '\ufeffclass Manager:\n    async def save(self):\n        self.persist()\n'.encode('utf-8')
        result = audit.analyze_source(raw, {'Manager.save': ('self.persist',)})
        self.assertTrue(result[0]['contrato_localizado'])

    def test_missing_files_report_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            report = audit.audit(directory)
        self.assertFalse(report['todos_contratos_localizados'])
        self.assertTrue(all(x['diagnostico'] == 'codigo_ausente_ou_invalido'
                            for x in report['arquivos']))

    def test_runtime_files_and_source_literals_are_not_exported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for filename, contracts in audit.CONTRACTS.items():
                # Only syntactic names and known call names may appear in reports.
                (root / filename).write_text('secret = "SENSITIVE_SENTINEL"\n', encoding='utf-8')
            (root / 'estrutura_regionais.json').write_text('not valid json', encoding='utf-8')
            report = audit.audit(root)
        self.assertNotIn('SENSITIVE_SENTINEL', json.dumps(report))
        self.assertFalse(report['cadastros_operacionais_lidos'])

    def test_unmapped_writes_include_nested_and_module_level_calls(self):
        raw = b'''gerenciador_regionais.salvar_regionais("PRIVATE")
def known():
    self.salvar_regionais()
    def callback():
        self.salvar_regionais("PRIVATE")
def new_writer():
    self._salvar_servidores("PRIVATE")
'''
        result = audit.unmapped_writes(raw, {'known': ('self.salvar_regionais',)})
        self.assertEqual([x['linha'] for x in result], [1, 5, 7])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_unmapped_writer_prevents_audit_success(self):
        with tempfile.TemporaryDirectory() as directory:
            for filename, contracts in audit.CONTRACTS.items():
                raw = (audit.ROOT / filename).read_bytes()
                if filename == 'gerenciar_regionais.py':
                    raw += b'\ndef unknown_writer():\n    gerenciador_regionais.salvar_regionais()\n'
                (Path(directory) / filename).write_bytes(raw)
            report = audit.audit(directory)
        self.assertFalse(report['todos_contratos_localizados'])
        self.assertEqual(len(report['arquivos'][0]['gravacoes_conhecidas_fora_do_mapa']), 1)

    def test_each_duplicate_definition_is_checked_for_unmapped_calls(self):
        raw = b'''def save():
    self._salvar_servidores()
def save():
    self.salvar_regionais()
'''
        result = audit.unmapped_writes(raw, {'save': ('self.salvar_regionais',)})
        self.assertEqual(result, [{'linha': 2, 'chamada': 'self._salvar_servidores'}])


if __name__ == '__main__':
    unittest.main()
