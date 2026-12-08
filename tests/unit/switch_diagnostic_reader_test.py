from dataclasses import replace
from datetime import datetime, timedelta
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from services import operational_postgres
from services import switch_reader as reader
from scripts.database import audit_switch_reader as audit
from tests.unit import switch_reader_test as fixtures


class SwitchDiagnosticReaderTest(unittest.TestCase):
    setUp = fixtures.SwitchReaderTest.setUp
    enable = fixtures.SwitchReaderTest.enable
    load = fixtures.SwitchReaderTest.load

    def test_validation_reasons_are_distinct_without_changing_acceptance(self):
        changed = list(self.rows[0])
        changed[15] = 'offline'
        for publication, rows, marker, now, reason in (
            (replace(self.publication, full_inventory=False), self.rows, self.marker, self.now, 'publicacao_incremental'),
            (replace(self.publication, rows=()), [], self.marker, self.now, 'publicacao_vazia'),
            (self.publication, self.rows, self.marker, self.now.replace(tzinfo=None), 'data_validacao_invalida'),
            (self.publication, self.rows, self.marker, self.now - timedelta(seconds=1), 'publicacao_futura'),
            (self.publication, self.rows, None, self.now, 'marcador_divergente'),
            (self.publication, [tuple(changed)], self.marker, self.now, 'conteudo_divergente'),
            (self.publication, self.rows * 2, self.marker, self.now, 'estrutura_invalida'),
        ):
            with self.subTest(reason=reason), self.assertRaises(reader.SwitchReadError) as error:
                reader.prepare_snapshot(publication, rows, marker, now)
            self.assertEqual(reader.failure_summary(error.exception)['codigo'], reason)
            self.assertEqual(reader.failure_summary(error.exception)['etapa'], 'validacao')

    def test_future_observation_has_its_own_reason(self):
        row = list(self.publication.rows[0])
        row[16] = self.now + timedelta(minutes=1)
        with self.assertRaises(reader.SwitchReadError) as error:
            reader.prepare_snapshot(replace(self.publication, rows=(tuple(row),)), [(*row, True)], self.marker, self.now)
        self.assertEqual(reader.failure_summary(error.exception)['codigo'], 'observacao_futura')

    def test_diagnostic_whitelists_codes_stages_and_sqlstate(self):
        for code, stage in (('PRIVATE', 'PRIVATE'), ([], {}), (None, None)):
            diagnostic = reader.sanitize_diagnostic({
                'codigo': code, 'etapa': stage, 'sqlstate': 'PRIVATE', 'password': 'PRIVATE',
            })
            self.assertEqual(diagnostic, {'codigo': 'falha_na_leitura', 'etapa': 'leitura_snapshot', 'sqlstate': None})
        for state in ('57014', '08006', '42501'):
            self.assertEqual(reader._sqlstate(state), state)
        for state in ('password', '1234', '12\n34', 'abcde', '１２３４５', 57014, []):
            self.assertIsNone(reader._sqlstate(state))

    def test_sql_failure_reports_exact_stage_without_raw_message(self):
        for phase in ('conexao', 'configuracao_transacao', 'identidade_sql', 'leitura_marcador', 'leitura_linhas'):
            with self.subTest(phase=phase):
                error = RuntimeError('PRIVATE_password_sql_and_host')
                error.sqlstate = '57014'
                connection = MagicMock()
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = self.marker
                cursor.fetchall.return_value = self.rows
                def execute(statement, *args):
                    if ((phase == 'configuracao_transacao' and statement.startswith('SET TRANSACTION'))
                            or (phase == 'leitura_marcador' and 'sincronizacoes_switches' in statement)
                            or (phase == 'leitura_linhas' and 'presente_no_snapshot' in statement)):
                        raise error
                cursor.execute.side_effect = execute
                with patch.object(reader, 'load_switch_publication', return_value=self.publication), \
                        patch.object(operational_postgres, 'connect_collector') as connect, \
                        patch.object(operational_postgres, '_identity') as identity:
                    connect.return_value.__enter__.return_value = connection
                    if phase == 'conexao':
                        connect.side_effect = error
                    if phase == 'identidade_sql':
                        identity.side_effect = error
                    with self.assertRaises(reader.SwitchReadError) as raised:
                        reader.fetch_snapshot()
                diagnostic = reader.failure_summary(raised.exception)
                self.assertEqual(diagnostic['etapa'], phase)
                self.assertEqual(diagnostic['sqlstate'], '57014')
                self.assertNotIn('PRIVATE', str(raised.exception))
                self.assertNotIn('PRIVATE', json.dumps(diagnostic))

    def test_publication_failure_is_distinguished_from_database_failure(self):
        with patch.object(reader, 'load_switch_publication', side_effect=OSError('PRIVATE_path')), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.SwitchReadError) as error:
                reader.fetch_snapshot()
        connect.assert_not_called()
        self.assertEqual(reader.failure_summary(error.exception)['etapa'], 'leitura_publicacao')

    def test_worker_publishes_sanitized_reason_then_clears_it_on_success(self):
        self.enable()
        logger = MagicMock()
        error = reader.SwitchReadError('marcador_divergente')
        with patch.object(reader, 'fetch_snapshot', side_effect=error):
            self.assertFalse(reader.refresh(logger))
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['diagnostico']['codigo'], 'marcador_divergente')
        self.assertIsNone(reader._loaded_at)
        self.assertIn('marcador_divergente', str(logger.warning.call_args_list))
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertTrue(reader.refresh())
        self.assertIsNone(json.loads(reader.STATUS_PATH.read_text())['diagnostico'])

    def test_audit_reports_direct_diagnostic_without_enabling_or_starting_worker(self):
        error = reader.SwitchReadError('conteudo_divergente')
        with patch.object(reader, 'fetch_snapshot', side_effect=error), \
                patch.object(reader, 'start_reader') as start, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result['diagnostico_consulta']['codigo'], 'conteudo_divergente')
        self.assertFalse(result['leitura_postgresql_habilitada'])
        self.assertFalse(self.config.exists())
        start.assert_not_called()

    def test_audit_exports_only_sanitized_persisted_reason(self):
        self.load()
        reader._publish_status('indisponivel_fallback_local', 0)
        status = json.loads(reader.STATUS_PATH.read_text())
        status['diagnostico'] = {'codigo': ['PRIVATE'], 'etapa': 'PRIVATE',
                                 'sqlstate': 'PRIVATE', 'raw_error': 'PRIVATE'}
        reader.STATUS_PATH.write_text(json.dumps(status))
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        self.assertFalse(result['leitor_preparado'])
        self.assertEqual(result['diagnostico_do_leitor']['codigo'], 'falha_na_leitura')
        self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
