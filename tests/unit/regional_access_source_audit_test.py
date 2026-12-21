import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_regional_access_source as audit


class RegionalAccessSourceAuditTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root/'regional_access.py').write_text(
            "raise RuntimeError('PRIVATE_MUST_NOT_EXECUTE')\n"
            "GROUP_REGIONALS={'GGS_SUPORTE_PRIVATE':{'REG_PRIVATE'}}\n", encoding='utf-8')
        (self.root/'output').mkdir()

    def source(self, kind, payload):
        path = self.root/'output'/audit.FILES[kind]
        path.write_text(json.dumps(payload), encoding='utf-8')
        return path

    def test_missing_files_do_not_create_empty_authorities_or_import_app(self):
        before = set(self.root.rglob('*'))
        report = audit.audit(self.root)
        self.assertTrue(report['auditoria_confirmada'])
        self.assertEqual(report['base_estatica_no_codigo']['vinculos'], 1)
        self.assertTrue(all(not source['presente'] for source in report['fontes'].values()))
        self.assertEqual(set(self.root.rglob('*')), before)
        self.assertFalse(report['aplicativo_importado'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_bindings_exclusions_overlap_and_duplicates_remain_separate(self):
        path = self.source('vinculos_exclusoes', {'mappings': {'PRIVATE_GROUP': ['PRIVATE_CODE', 'PRIVATE_CODE']},
            'excluded': {'PRIVATE_GROUP': ['PRIVATE_CODE']}, 'updated_at': '2026-12-21T09:00:00'})
        original = path.read_bytes()
        report = audit.audit(self.root)
        data = report['fontes']['vinculos_exclusoes']
        self.assertEqual(data['adicionais']['vinculos'], 2)
        self.assertEqual(data['adicionais']['duplicados_exatos'], 1)
        self.assertEqual(data['exclusoes']['vinculos'], 1)
        self.assertEqual(data['vinculos_nas_duas_listas'], 1)
        self.assertEqual(path.read_bytes(), original)
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_discoveries_and_audits_export_only_fixed_categories(self):
        self.source('grupos_descobertos', {'groups': {
            'PRIVATE_ONE': {'status': 'pending', 'first_seen': '2026-12-21T09:00:00'},
            'PRIVATE_TWO': {'status': 'PRIVATE_STATUS', 'PRIVATE_FIELD': 'PRIVATE_VALUE'}}})
        self.source('auditoria_administrativa', {'events': [
            {'action': 'add', 'timestamp': '2026-12-21T09:00:00-03:00', 'actor': 'PRIVATE_ACTOR',
             'source_ip': 'PRIVATE_IP', 'group': 'PRIVATE_GROUP'},
            {'action': 'PRIVATE_ACTION', 'timestamp': 'PRIVATE_TIME'}]})
        report = audit.audit(self.root)
        self.assertTrue(report['auditoria_confirmada'])
        self.assertEqual(report['fontes']['grupos_descobertos']['estados'], {'pending': 1, 'outro_ou_ausente': 1})
        self.assertEqual(report['fontes']['grupos_descobertos']['campos_grupos_desconhecidos'], 1)
        self.assertEqual(report['fontes']['auditoria_administrativa']['eventos'], 2)
        self.assertEqual(report['fontes']['auditoria_administrativa']['eventos_sem_autor_preenchido'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_invalid_json_duplicate_keys_and_non_object_are_not_empty_success(self):
        path = self.root/'output'/audit.FILES['vinculos_exclusoes']
        for raw in ('{"mappings":{},"mappings":{}}', '[]', '{"x":NaN}', 'PRIVATE_INVALID',
                    '{"mappings":{"PRIVATE":"NOT_A_LIST"}}'):
            with self.subTest(raw=raw):
                path.write_text(raw)
                report = audit.audit(self.root)
                self.assertFalse(report['auditoria_confirmada'])
                self.assertFalse(report['fontes']['vinculos_exclusoes']['leitura_confirmada'])
                self.assertNotIn('PRIVATE', json.dumps(report))

    def test_unsupported_fields_are_counted_and_never_silently_approved_for_load(self):
        self.source('vinculos_exclusoes', {'PRIVATE_KEY': 'PRIVATE_VALUE'})
        report = audit.audit(self.root)
        self.assertEqual(report['fontes']['vinculos_exclusoes']['campos_raiz_desconhecidos'], 1)
        self.assertTrue(report['campos_desconhecidos_exigem_revisao_antes_da_carga'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_oversized_source_and_unreadable_static_catalog_stop_confirmation(self):
        self.source('vinculos_exclusoes', {'mappings': {'PRIVATE': ['PRIVATE']}})
        with patch.object(audit, 'MAX_BYTES', 10):
            self.assertFalse(audit.audit(self.root)['auditoria_confirmada'])
        (self.root/'regional_access.py').write_text('PRIVATE_PARSE_ERROR ???')
        report = audit.audit(self.root)
        self.assertFalse(report['auditoria_confirmada'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_reparse_points_and_escape_paths_are_refused(self):
        from types import SimpleNamespace
        path = self.source('vinculos_exclusoes', {})
        original = Path.lstat
        def metadata(value):
            if value == path:
                return SimpleNamespace(st_mode=0, st_file_attributes=0x400)
            return original(value)
        with patch.object(Path, 'lstat', metadata):
            self.assertFalse(audit.audit(self.root)['auditoria_confirmada'])
        with self.assertRaises(ValueError):
            audit.read_file(self.root, self.root.parent/'PRIVATE')

    def test_dates_are_classified_without_converting_or_guessing(self):
        self.assertEqual(audit.moment('2026-12-21T09:00:00'), 'sem_fuso')
        self.assertEqual(audit.moment('2026-12-21T12:00:00Z'), 'com_fuso')
        self.assertEqual(audit.moment(None), 'ausente')
        self.assertEqual(audit.moment('2026-12-21'), 'invalida')

    def test_bom_is_reported_instead_of_silently_promoting_ignored_source(self):
        path = self.source('vinculos_exclusoes', {'mappings': {'PRIVATE': ['PRIVATE']}})
        path.write_bytes(b'\xef\xbb\xbf'+path.read_bytes())
        report = audit.audit(self.root)
        self.assertTrue(report['fontes']['vinculos_exclusoes']['bom_utf8_presente'])
        self.assertFalse(report['fonte_efetiva_no_processo_web_comprovada'])
        self.assertNotIn('PRIVATE', json.dumps(report))


if __name__ == '__main__':
    unittest.main()
