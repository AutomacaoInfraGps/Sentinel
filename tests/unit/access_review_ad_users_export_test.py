"""Testes isolados: nao acessam AD, credenciais ou configuracao local."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from uuid import uuid4
from zipfile import ZipFile
from openpyxl import load_workbook

BASE = Path(__file__).resolve().parents[2] / 'services/access_review_v1'
spec = importlib.util.spec_from_file_location('users_export_test', BASE/'automation/src/export_domain_users.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


class AdUsersIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def workbook(self, *, missing=0, active=True):
        source = self.root/'data.json'
        source.write_text(json.dumps({
            'coleta': '28/10/2026 - 10:00', 'quantidade': 1,
            'contas_consultadas': 1 + missing, 'contas_sem_status': missing,
            'usuarios': [{'Nome': '=1+1', 'Login': 'teste', 'Departamento': 'TI', 'Ativo': active}]
        }), encoding='utf-8')
        target = self.root/'Usuarios AD - Ativos.xlsx'
        exporter.export(source, target)
        return target

    def test_xlsx_valid_filters_summary_and_literal_text(self):
        target = self.workbook()
        self.assertTrue(exporter.validate_xlsx(target)['valido'])
        book = load_workbook(target)
        self.addCleanup(book.close)
        sheet = book['Usuarios AD ativos']
        self.assertEqual(sheet.freeze_panes, 'A3')
        self.assertTrue(all(page['A1'].value == 'Classificação: RESTRITA' for page in book.worksheets))
        self.assertTrue(all('Classificação: RESTRITA' in page.oddFooter.center.text for page in book.worksheets))
        self.assertEqual(sheet.auto_filter.ref, 'A2:I3')
        self.assertEqual(sheet['A3'].value, '=1+1')
        self.assertEqual(sheet['A3'].data_type, 's')
        self.assertEqual(book['Resumo por departamento']['B3'].value, 1)
        with ZipFile(target) as archive:
            self.assertFalse(any(name.startswith('xl/tables/') for name in archive.namelist()))

    def test_partial_is_not_approved(self):
        self.assertFalse(exporter.validate_xlsx(self.workbook(missing=10))['valido'])

    def test_disabled_or_unknown_cannot_be_exported(self):
        with self.assertRaises(ValueError):
            self.workbook(active=False)
        with self.assertRaises(ValueError):
            self.workbook(active=None)

    def test_registry_and_download_include_xlsx(self):
        # Carrega documents com settings sintetico, sem inicializar Sentinel.
        name = '_ad_export_test_package'
        package = types.ModuleType(name)
        package.__path__ = [str(BASE)]
        settings = types.ModuleType(name + '.settings')
        settings.AREAS = {'windows': ('AD', 'ServidoresWindows')}
        settings.DATA_ROOT = self.root
        entries = {name: package, name+'.settings': settings}
        previous = {key: sys.modules.get(key) for key in entries}
        sys.modules.update(entries)
        try:
            spec = importlib.util.spec_from_file_location(name+'.documents', BASE/'documents.py')
            documents = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(documents)
            output = self.root/'dados/execucoes/ServidoresWindows'
            output.mkdir(parents=True)
            xlsx = output/'Usuarios AD - Ativos.xlsx'
            xlsx.write_bytes(self.workbook().read_bytes())
            docx = output/'Auditoria Galaxia Servidores Windows - Teste Completo.docx'
            docx.write_bytes(b'synthetic document for registry test')
            execution = str(uuid4())
            documents.approve_documents(self.root, 'windows', [docx, xlsx], execution)
            with documents.build_documents_zip(self.root, execution_id=execution, audit_ids=['windows']) as bundle:
                with ZipFile(bundle) as archive:
                    self.assertEqual(len(archive.namelist()), 2)
                    self.assertIn('ServidoresWindows/Usuarios AD - Ativos.xlsx', archive.namelist())
            self.assertFalse(documents._final_name('windows', 'Usuarios AD - Ativos - PARCIAL.xlsx'))
            xlsx_approved = self.root/'dados/documentos'/execution/'ServidoresWindows'/xlsx.name
            xlsx_approved.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                documents.build_documents_zip(self.root, execution_id=execution)
        finally:
            for key, value in previous.items():
                if value is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = value


if __name__ == '__main__':
    unittest.main()
