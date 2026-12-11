"""Notification-state audits preserve exact user identities, unknown clocks and privacy."""

from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_notification_state_sources as audit

NOW = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)


def payload():
    return {'users': {'PRIVATE_USER': {'seen_ids': ['a' * 24], 'dismissed_ids': ['a' * 24],
                                      'viewed_at': '2026-12-10T14:00:00',
                                      'cleared_at': '2026-12-10T17:00:00+00:00'}}}


class NotificationStateSourcesAuditTest(unittest.TestCase):
    def test_aggregate_privacy_and_naive_clock_not_converted(self):
        source = payload()
        before = deepcopy(source)
        result = audit.audit_payload(source, NOW)
        self.assertEqual(result['usuarios'], 1)
        self.assertEqual(result['ids_vistos_e_dispensados_mesmo_usuario'], 1)
        self.assertEqual(result['horarios_por_campo']['viewed_at'], {'sem_fuso': 1})
        self.assertTrue(result['estrutura_compativel_com_listas_textuais'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertNotIn('a' * 24, json.dumps(result))
        self.assertEqual(source, before)

    def test_exact_users_not_merged_and_shared_id_not_global_read_state(self):
        data = payload()
        data['users']['private_user'] = {'seen_ids': ['a' * 24]}
        data['users'][' PRIVATE_USER '] = {'seen_ids': ['OTHER_PRIVATE']}
        result = audit.audit_payload(data, NOW)
        self.assertEqual(result['usuarios'], 3)
        self.assertEqual(result['grupos_candidatos_colisao_apos_normalizacao'], 1)
        self.assertEqual(result['identidades_com_espacos_externos'], 1)
        self.assertEqual(result['ids_em_varios_usuarios_sem_fusao'], 1)

    def test_duplicate_ids_and_external_text_are_not_normalized_or_removed(self):
        data = payload()
        data['users']['PRIVATE_USER']['seen_ids'] = ['a' * 24, 'a' * 24, ' EXTERNAL_PRIVATE ', 'external_private']
        result = audit.audit_payload(data, NOW)['listas']['seen_ids']
        self.assertEqual(result['itens'], 4)
        self.assertEqual(result['duplicados_exatos'], 1)
        self.assertEqual(result['ids_com_espacos_externos'], 1)
        self.assertEqual(result['formatos'], {'hex_24': 2, 'outro_textual': 2})

    def test_invalid_lists_items_and_states_are_counted_not_silently_approved(self):
        data = {'users': {'': [], 'PRIVATE': {'seen_ids': 'bad', 'dismissed_ids': [False, {}, [], None, 3, '']}}}
        result = audit.audit_payload(data, NOW)
        self.assertFalse(result['estrutura_compativel_com_listas_textuais'])
        self.assertEqual(result['estados_de_usuario_invalidos'], 1)
        self.assertEqual(result['identidades_vazias'], 1)
        self.assertEqual(result['listas']['seen_ids']['invalidas'], 1)
        self.assertEqual(result['listas']['dismissed_ids']['itens_invalidos'], 6)

    def test_missing_and_null_lists_and_empty_users_are_distinct(self):
        result = audit.audit_payload({'users': {'PRIVATE': {'seen_ids': None}}}, NOW)
        self.assertEqual(result['listas']['seen_ids']['nulas'], 1)
        self.assertEqual(result['listas']['dismissed_ids']['ausentes'], 1)
        self.assertEqual(result['usuarios_sem_marcas'], 1)
        self.assertTrue(result['estrutura_compativel_com_listas_textuais'])
        self.assertEqual(audit.audit_payload({'users': {}}, NOW)['usuarios'], 0)

    def test_boundaries_and_unknown_fields_never_export_field_names_or_values(self):
        data = {'users': {'PRIVATE': {'seen_ids': ['x'] * 2001, 'SECRET_PRIVATE': 'PASSWORD_PRIVATE'}},
                'UNKNOWN_PRIVATE': {'password': 'secret'}}
        result = audit.audit_payload(data, NOW)
        self.assertEqual(result['listas']['seen_ids']['usuarios_acima_limite_atual_2000'], 1)
        self.assertEqual(result['campos_raiz_desconhecidos'], 1)
        self.assertEqual(result['campos_de_usuario_desconhecidos'], 1)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_dates_missing_invalid_future_and_aware_categories(self):
        for stamp, kind, future in ((None, 'ausente', 0), ('bad', 'invalido', 0), (False, 'invalido', 0),
                                    ('2026-12-10', 'invalido', 0), ('2026-12-11T12:00:00', 'sem_fuso', 0),
                                    ('2026-12-11T12:00:00Z', 'com_fuso', 1)):
            result = audit.audit_payload({'users': {'PRIVATE': {'viewed_at': stamp}}}, NOW)
            self.assertEqual(result['horarios_por_campo']['viewed_at'], {kind: 1})
            self.assertEqual(result['horarios_com_fuso_futuros'], future)

    def test_invalid_envelopes_and_duplicate_json_keys_blocked(self):
        for data in ([], None, {}, {'users': []}):
            with self.assertRaises(ValueError):
                audit.audit_payload(data, NOW)
        with self.assertRaises(ValueError):
            audit.audit_payload(payload(), NOW.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            json.loads('{"users":{},"users":{}}', object_pairs_hook=audit._unique_keys)

    def test_file_audit_stable_read_preserves_bytes_and_reports_missing_not_empty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(audit.audit_source(root, NOW)['fonte'], {'situacao': 'ausente'})
            (root / 'output').mkdir()
            path = root / 'output/notification_user_state.json'
            raw = json.dumps(payload()).encode()
            path.write_bytes(raw)
            result = audit.audit_source(root, NOW)
            self.assertEqual(result['fonte']['situacao'], 'lido')
            self.assertFalse(result['postgresql_acessado'])
            self.assertFalse(result['arquivos_modificados'])
            self.assertTrue(result['marcas_nao_comprovam_resolucao_do_alerta'])
            self.assertEqual(path.read_bytes(), raw)
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_changed_source_does_not_publish_mixed_counts(self):
        with patch.object(Path, 'read_bytes', side_effect=[json.dumps(payload()).encode(), b'{"users":{}}']):
            result = audit.audit_source(now=NOW)
        self.assertEqual(result['fonte'], {'situacao': 'alterado_durante_leitura'})

    def test_raw_read_errors_and_broken_json_are_sanitized(self):
        for value in (b'{"users":{},"users":{}}', b'bad', b'\xff'):
            with patch.object(Path, 'read_bytes', return_value=value):
                self.assertEqual(audit.audit_source(now=NOW)['fonte']['situacao'], 'leitura_ou_estrutura_invalida')
        with patch.object(Path, 'read_bytes', side_effect=OSError('SECRET_PRIVATE')):
            self.assertNotIn('PRIVATE', json.dumps(audit.audit_source(now=NOW)))

    def test_cli_guards_before_source_read(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'audit_source') as run, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
                run.assert_not_called()

    def test_cli_exit_code_and_aggregate_result(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}):
            for state, code in (('lido', 0), ('ausente', 0), ('alterado_durante_leitura', 1)):
                with patch.object(audit, 'audit_source', return_value={'fonte': {'situacao': state}}), \
                        patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertEqual(audit.main([]), code)
                    self.assertEqual(json.loads(output.getvalue())['fonte']['situacao'], state)


if __name__ == '__main__':
    unittest.main()
