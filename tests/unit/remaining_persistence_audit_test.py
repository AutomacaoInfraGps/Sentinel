import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_remaining_persistence as audit


class RemainingPersistenceAuditTest(unittest.TestCase):
    def test_aliases_and_file_writes_are_candidates_without_exporting_literals(self):
        source = '''
import sqlite3 as db
from json import dump as save
db.connect('SECRET_PRIVATE')
save({'password':'SECRET_PRIVATE'}, stream)
path.write_text('SECRET_PRIVATE')
open('SECRET_PRIVATE', 'wb')
'''
        report = audit.analyze_python(source)
        self.assertEqual(report, {'sqlite': 1, 'json_gravado': 1, 'arquivo_texto_gravado': 1,
                                  'arquivo_aberto_para_escrita': 1})
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_read_only_file_and_json_serialization_are_not_marked_as_writes(self):
        self.assertEqual(audit.analyze_python("import json\nopen('source','rb')\njson.dumps({})"), {})

    def test_generated_archived_test_and_escape_paths_are_excluded(self):
        for path in ('tests/test_app.py', 'services/access_review_v1/rigel_test.py',
                     'services/alertad_v2/tests/test_example.py', '.homologacao/a.py',
                     'instance/reviews/app.py', '../secret.py', '/outside.py',
                     'scripts/database/audit.py'):
            self.assertFalse(audit.selected(path), path)
        self.assertTrue(audit.selected('services/access_review_v1/persistence.py'))

    def test_source_is_never_executed_and_runtime_data_files_are_not_opened(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'app.py'
            source.write_text("raise RuntimeError('SECRET_PRIVATE')\nimport sqlite3\nsqlite3.connect('SECRET_PRIVATE')")
            report = audit.audit_code(root, files=['app.py'])
        self.assertTrue(report['auditoria_confirmada'])
        self.assertEqual(report['arquivos_codigo_examinados'], 1)
        self.assertFalse(report['aplicativo_importado'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_javascript_is_a_candidate_and_not_claimed_to_be_backend_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'theme.js').write_text("localStorage.setItem('SECRET_PRIVATE','SECRET_PRIVATE')")
            report = audit.audit_code(root, files=['theme.js'])
        self.assertEqual(report['familias']['demais_modulos_a_classificar']['ocorrencias_por_tipo'],
                         {'armazenamento_navegador': 1})
        self.assertTrue(report['ocorrencia_no_codigo_nao_prova_uso_ativo'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_parse_failure_does_not_publish_a_complete_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'broken.py').write_text('SECRET_PRIVATE ???')
            report = audit.audit_code(root, files=['broken.py'])
        self.assertFalse(report['auditoria_confirmada'])
        self.assertEqual(report['arquivos_nao_examinados'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_new_modules_are_identified_without_claiming_powershell_coverage(self):
        self.assertEqual(audit.family('services/ad_maintenance/notify.py'), 'manutencao_ad')
        self.assertEqual(audit.family('services/replication_runtime.py'), 'replicacao_diagnosticos')
        report = audit.audit_code(files=[])
        self.assertTrue(report['fontes_powershell_nao_examinadas'])


if __name__ == '__main__':
    unittest.main()
