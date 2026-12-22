from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import audit_access_review_configuration_source as audit


class ConfigurationSourceAuditTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root/'config').mkdir()

    def write(self, name, value):
        (self.root/'config'/f'{name}.json').write_text(json.dumps(value), encoding='utf-8-sig')

    def test_inventory_does_not_export_config_values_or_unknown_keys(self):
        self.write('auditorias', {'areas':['windows','linux'],'tentativas':3, 'PRIVATE_UNKNOWN': 'PRIVATE_VALUE'})
        self.write('linux', {'zabbix_url':'https://PRIVATE_USER:PRIVATE_PASSWORD@PRIVATE_HOST/path?sig=PRIVATE_SIG',
                           'grafana_url':'https://PRIVATE_GRAFANA', 'verify_tls':True, 'allow_http':False,
                           'password':'PRIVATE_PASSWORD','token':{'credential_ref':'PRIVATE_REFERENCE'}})
        self.write('notifications', {'sino_habilitado':True})
        result = audit.audit(self.root)
        text = json.dumps(result)
        self.assertTrue(result['auditoria_confirmada'])
        self.assertNotIn('PRIVATE', text)
        linux = result['fontes']['linux']
        self.assertEqual(linux['campos_sigilosos_sem_referencia'], 1)
        self.assertEqual(linux['referencias_credenciais_declaradas'], 1)
        self.assertTrue(linux['enderecos']['zabbix_url']['usuario_ou_senha_embutidos'])
        self.assertTrue(linux['enderecos']['zabbix_url']['query_ou_fragmento_presente'])
        self.assertEqual(result['fontes']['auditorias']['campos_raiz_desconhecidos'], 1)
        self.assertFalse(linux['validacao_funcional_completa'])

    def test_missing_files_are_inventory_information_not_migration_proof(self):
        result = audit.audit(self.root)
        self.assertTrue(result['auditoria_confirmada'])
        self.assertTrue(all(source == {'presente':False} for source in result['fontes'].values()))
        self.assertTrue(result['arquivos_ausentes_nao_comprovam_migracao'])

    def test_invalid_duplicate_nonfinite_or_nonobject_json_is_rejected(self):
        for raw in ('[]', '{', '{"password":"PRIVATE", "password":"OTHER"}', '{"value":NaN}', '{"value":1e999}'):
            with self.subTest(raw=raw):
                (self.root/'config/auditorias.json').write_text(raw, encoding='utf-8')
                result = audit.audit(self.root)
                self.assertFalse(result['auditoria_confirmada'])
                self.assertFalse(result['fontes']['auditorias']['leitura_confirmada'])
                self.assertNotIn('PRIVATE', json.dumps(result))

    def test_change_between_reads_is_not_confirmed(self):
        original = audit.read_bytes
        counter = 0
        self.write('notifications', {'sino_habilitado':True})
        def read(path):
            nonlocal counter
            if path.name == 'notifications.json':
                counter += 1
                return b'{"sino_habilitado":true}' if counter == 1 else b'{"sino_habilitado":false}'
            return original(path)
        with patch.object(audit, 'read_bytes', side_effect=read):
            result = audit.audit(self.root)
        self.assertFalse(result['auditoria_confirmada'])
        self.assertFalse(result['fontes']['notifications']['segunda_leitura_confere'])

    def test_denied_or_oversized_file_does_not_leak_exception_or_read_content(self):
        with patch.object(audit, 'read_bytes', side_effect=PermissionError('PRIVATE_PATH')):
            result = audit.audit(self.root)
        self.assertFalse(result['auditoria_confirmada'])
        self.assertIsNone(result['fontes']['linux']['presente'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        path = self.root/'config/linux.json'
        path.write_bytes(b' '*(audit.MAX_BYTES+1))
        with patch.object(Path, 'open', side_effect=AssertionError('Oversized content must not open')):
            result = audit.audit(self.root)
        self.assertFalse(result['auditoria_confirmada'])

    def test_reparse_point_and_unbounded_tree_are_rejected(self):
        self.write('auditorias', {'areas':['windows']})
        original = Path.lstat
        from types import SimpleNamespace
        def lstat(path):
            if path.name == 'auditorias.json':
                return SimpleNamespace(st_mode=0o100600, st_file_attributes=0x400)
            return original(path)
        with patch.object(Path, 'lstat', autospec=True, side_effect=lstat):
            self.assertFalse(audit.audit(self.root)['auditoria_confirmada'])
        for value in ([None]*10001, [[[[[[[[[[[[[[[[[[[[[[None]]]]]]]]]]]]]]]]]]]]]]):
            with self.assertRaises(ValueError):
                audit.tree_counts(value)

    def test_only_six_fixed_config_files_are_read_and_contents_unchanged(self):
        for name in audit.FIELDS:
            self.write(name, {})
        (self.root/'credentials').mkdir()
        (self.root/'credentials/credentials.json').write_text('PRIVATE_SECRET')
        before = {path:path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        original = audit.read_bytes
        def read(path):
            self.assertEqual(path.parent, self.root/'config')
            self.assertIn(path.stem, audit.FIELDS)
            return original(path)
        with patch.object(audit, 'read_bytes', side_effect=read) as reader:
            result = audit.audit(self.root)
        self.assertEqual(reader.call_count, 12)
        self.assertTrue(result['auditoria_confirmada'])
        self.assertEqual(before, {path:path.read_bytes() for path in self.root.rglob('*') if path.is_file()})

    def test_main_returns_sanitized_json_and_exit_status(self):
        for confirmed, status in ((True,0),(False,1)):
            with patch.object(audit, 'audit', return_value={'auditoria_confirmada':confirmed}), \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(audit.main(), status)
            self.assertEqual(json.loads(output.getvalue()), {'auditoria_confirmada':confirmed})


if __name__ == '__main__':
    unittest.main()
