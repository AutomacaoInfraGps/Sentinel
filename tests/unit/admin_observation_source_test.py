import copy
import io
import json
from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

from scripts.database import audit_admin_observation_source as source


def sample():
    return {'atualizado_em': '2026-12-15T14:00:00', 'dispositivos': {
        'PRIVATE_DEVICE': {'nome': 'PRIVATE_NAME', 'tipo': 'fortigate',
                           'admins': ['PRIVATE_ACCOUNT'], 'novos': [], 'removidos': [],
                           'remocoes_pendentes': ['PRIVATE_MISSING'], 'consulta_valida': False,
                           'consulta_indisponivel': True, 'motivo': 'PRIVATE_SECRET',
                           'ultima_coleta_valida': '2026-12-14T12:00:00-03:00'}},
            'admin_eventos': [{'message': 'PRIVATE_EVENT'}], 'total_disp': 1}


class AdminObservationSourceTest(unittest.TestCase):
    def audit(self, document):
        return source.audit(json.dumps(document).encode())

    def test_aggregate_only_and_no_mutation_or_identity_exports(self):
        document = sample()
        before = copy.deepcopy(document)
        result = self.audit(document)
        self.assertEqual(document, before)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(result['dispositivos'], 1)
        self.assertEqual(result['eventos_declarados'], {'situacao': 'lista', 'itens': 1})
        for name in ('baseline_acessada', 'cofre_acessado', 'postgresql_acessado',
                     'aplicativo_importado', 'coletor_executado', 'backend_alterado'):
            self.assertFalse(result[name])

    def test_retained_accounts_and_pending_removal_are_not_new_approvals(self):
        result = self.audit(sample())
        self.assertEqual(result['dispositivos_com_contas_sem_consulta_valida_declarada'], 1)
        self.assertEqual(result['dispositivos_com_remocoes_pendentes'], 1)
        self.assertTrue(result['sequencia_de_duas_coletas_nao_validada_por_snapshot'])
        self.assertTrue(result['contas_observadas_nao_sao_aprovacoes'])

    def test_dates_are_classified_not_converted(self):
        result = self.audit(sample())
        self.assertEqual(result['publicacao'], 'sem_fuso')
        self.assertEqual(result['ultima_coleta_valida'], {'com_fuso': 1})
        self.assertFalse(result['datas_convertidas_ou_inferidas'])

    def test_missing_null_invalid_and_false_flags_are_distinct(self):
        document = sample()
        document['dispositivos']['PRIVATE_DEVICE'].update(
            offline=None, sem_permissao='PRIVATE_INVALID')
        result = self.audit(document)['indicadores']
        self.assertEqual(result['offline'], {'nulo': 1})
        self.assertEqual(result['sem_permissao'], {'invalido': 1})
        self.assertEqual(result['monitoramento_limitado'], {'ausente': 1})
        self.assertEqual(result['consulta_valida'], {'nao': 1})

    def test_lists_preserve_missing_null_invalid_duplicate_and_space_information(self):
        document = sample()
        device = document['dispositivos']['PRIVATE_DEVICE']
        device.pop('novos')
        device.update(admins=['A', 'A', ' A ', '', 1], removidos=None, remocoes_pendentes={})
        result = self.audit(document)['listas']
        self.assertEqual(result['admins']['itens'], 5)
        self.assertEqual(result['admins']['itens_invalidos'], 2)
        self.assertEqual(result['admins']['duplicados_exatos'], 1)
        self.assertEqual(result['admins']['itens_com_espacos_externos'], 1)
        self.assertEqual(result['novos']['ausente'], 1)
        self.assertEqual(result['removidos']['nula'], 1)
        self.assertEqual(result['remocoes_pendentes']['invalida'], 1)

    def test_unknown_fields_are_counted_not_exported(self):
        document = sample()
        document['PRIVATE_FIELD'] = 'PRIVATE_SECRET'
        document['dispositivos']['PRIVATE_DEVICE']['PRIVATE_FIELD'] = 'PRIVATE_SECRET'
        result = self.audit(document)
        self.assertEqual(result['campos_raiz_desconhecidos'], 1)
        self.assertEqual(result['campos_dispositivos_desconhecidos'], 1)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_invalid_devices_and_contradictory_flags_are_reported(self):
        document = sample()
        document['dispositivos'].update({'': None, ' A ': []})
        document['dispositivos']['PRIVATE_DEVICE']['consulta_valida'] = True
        result = self.audit(document)
        self.assertEqual(result['dispositivos_invalidos'], 2)
        self.assertEqual(result['chaves_vazias'], 1)
        self.assertEqual(result['chaves_com_espacos_externos'], 1)
        self.assertEqual(result['indicadores_de_consulta_contraditorios'], 1)

    def test_empty_snapshot_is_not_missing_source(self):
        result = self.audit({'dispositivos': {}})
        self.assertEqual(result['dispositivos'], 0)
        self.assertEqual(result['eventos_declarados']['situacao'], 'ausente')

    def test_totals_do_not_accept_boolean_or_infer_health(self):
        document = sample()
        document.update(total_ok=True, total_alertas=-1, total_disp=99)
        self.assertEqual(self.audit(document)['totais_declarados_validos'], {'total_disp': 99})

    def test_malformed_duplicate_nonfinite_and_oversized_sources_rejected(self):
        for raw in (b'', b'[]', b'{}', b'{"dispositivos":{},"dispositivos":{}}',
                    b'{"dispositivos":{},"x":NaN}', b'\xff', b' ' * (source.MAX_BYTES + 1)):
            with self.subTest(size=len(raw)), self.assertRaises((ValueError, UnicodeError)):
                source.audit(raw)

    def test_cli_success_only_reads_the_selected_source(self):
        raw = json.dumps(sample()).encode()
        output = io.StringIO()
        with patch.object(source, '_read', return_value=raw) as read, redirect_stdout(output):
            self.assertEqual(source.main(['--source', 'synthetic.json']), 0)
        self.assertEqual(read.call_count, 2)
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_cli_changed_or_missing_source_fails_without_exception_details(self):
        raw = json.dumps(sample()).encode()
        for effects in ([raw, b'{}'], [PermissionError('PRIVATE_PATH')]):
            output = io.StringIO()
            with patch.object(source, '_read', side_effect=effects), redirect_stdout(output):
                self.assertEqual(source.main([]), 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result['modo'], 'auditoria_nao_confirmada')
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_simulation_validates_complete_payload_and_does_not_export_values(self):
        document = sample()
        document['admin_eventos'] = [{'msg': 'PRIVATE_EVENT', 'timestamp': 1760000000}]
        raw = json.dumps(document).encode()
        result = source.simulate(raw)
        self.assertEqual(result['modo'], 'simulacao_observacoes_admins_sem_banco')
        self.assertRegex(result['digest_carga'], r'^[0-9a-f]{64}$')
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertFalse(result['postgresql_acessado'])
        self.assertEqual(result['digest_carga'], source.simulate(
            json.dumps(document, indent=2, sort_keys=True).encode())['digest_carga'])
        document['dispositivos']['PRIVATE_DEVICE']['admins'].append('PRIVATE_NEW')
        self.assertNotEqual(result['digest_carga'], source.simulate(json.dumps(document).encode())['digest_carga'])

    def test_simulation_rejects_unknown_event_fields_and_requires_explicit_empty(self):
        from services.admin_observation_repository import AdminObservationError
        with self.assertRaises(AdminObservationError):
            source.simulate(json.dumps(sample()).encode())
        with self.assertRaises(AdminObservationError):
            source.simulate(b'{"dispositivos":{}}')
        self.assertEqual(source.simulate(b'{"dispositivos":{}}', allow_empty=True)['dispositivos'], 0)

    def test_simulation_cli_and_allow_empty_without_simulation(self):
        document = sample()
        document['admin_eventos'] = []
        raw = json.dumps(document).encode()
        for args, expected in ((['--simulate'], 0), (['--allow-empty'], 1)):
            with patch.object(source, '_read', return_value=raw), redirect_stdout(io.StringIO()):
                self.assertEqual(source.main(args), expected)


if __name__ == '__main__':
    unittest.main()
