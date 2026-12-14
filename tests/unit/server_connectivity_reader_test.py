from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest.mock import MagicMock, patch

from services import server_connectivity_reader as reader
from services import server_connectivity as shared


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


def row(code='REG_A', identifier='same-id', address='192.0.2.1', age=5, status='online'):
    stamp = NOW - timedelta(seconds=age)
    return (code, identifier, address, stamp, True, status, stamp, 0.1, None)


class ConnectivityReaderTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        contexts = [
            patch.object(reader, 'CONFIG_PATH', self.root / 'read.json'),
            patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
            patch.object(reader, '_snapshot', {}), patch.object(reader, '_loaded_at', None),
            patch.object(reader, 'datetime', wraps=datetime),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}),
        ]
        for context in contexts:
            context.start()
            self.addCleanup(context.stop)
        reader.datetime.now.return_value = NOW
        self.server = {'id': 'same-id', 'ip': '192.0.2.1', 'status': 'offline'}

    def enable(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}')

    def load(self, rows=None):
        self.enable()
        with patch.object(reader, 'fetch_rows', return_value=rows or [row()]):
            self.assertTrue(reader.refresh())

    def test_disabled_missing_invalid_or_wrong_host_never_queries_sql(self):
        for machine, config in [('OTHER', '{"enabled":true}'), ('RIGEL', '{}'),
                                ('RIGEL', '{"enabled":"true"}'), ('RIGEL', 'bad'), ('RIGEL', '[]')]:
            reader.CONFIG_PATH.write_text(config)
            with patch.dict(os.environ, {'COMPUTERNAME': machine}), patch.object(reader, 'fetch_rows') as fetch:
                self.assertFalse(reader.refresh())
                self.assertIsNone(reader.lookup(self.server, 'REG_A'))
                fetch.assert_not_called()

    def test_default_lookup_has_no_config_credentials_or_sql_io(self):
        with patch.object(reader, 'enabled') as check_flag, patch.object(reader, 'fetch_rows') as fetch:
            self.assertIsNone(reader.lookup(self.server, 'REG_A'))
        check_flag.assert_not_called()
        fetch.assert_not_called()

    def test_snapshot_is_published_only_after_read_transaction_finishes(self):
        self.enable()
        events = []
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch('services.operational_postgres._identity'), \
                patch.object(reader, '_publish_status', side_effect=lambda *_: events.append('status')):
            connection = connect.return_value.__enter__.return_value
            connection.cursor.return_value.__enter__.return_value.fetchall.return_value = [row()]
            connect.return_value.__exit__.side_effect = lambda *_: events.append('transaction_finished')
            self.assertTrue(reader.refresh())
        self.assertEqual(events, ['transaction_finished', 'status'])

    def test_background_start_is_singleton_and_daemon(self):
        existing = MagicMock()
        existing.is_alive.return_value = True
        with patch.object(reader, '_worker', existing):
            self.assertIs(reader.start_reader(), existing)
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            reader.start_reader()
            self.assertTrue(thread.call_args.kwargs['daemon'])
            thread.return_value.start.assert_called_once_with()

    def test_lookup_uses_exact_regional_id_and_ip_without_querying_or_mutating(self):
        self.load([row(), row('REG_B', address='192.0.2.2', status='offline')])
        with patch.object(reader, 'fetch_rows') as fetch:
            result = reader.lookup(self.server, 'REG_A')
            self.assertEqual(result['status'], 'online')
            self.assertIsNone(reader.lookup(self.server, 'REG_B'))
            self.assertIsNone(reader.lookup(dict(self.server, id='other'), 'REG_A'))
            self.assertIsNone(reader.lookup(self.server))
            result['status'] = 'offline'
            self.assertEqual(reader.lookup(self.server, 'REG_A')['status'], 'online')
            fetch.assert_not_called()

    def test_disabling_flag_immediately_falls_back_even_with_loaded_snapshot(self):
        self.load()
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertIsNone(reader.lookup(self.server, 'REG_A'))
        reader.refresh()
        self.assertEqual(reader._snapshot, {})
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['modo'], 'desabilitado')

    def test_expired_snapshot_or_old_observation_cannot_be_used(self):
        self.load()
        with patch.object(reader, '_loaded_at', monotonic() - 11):
            self.assertIsNone(reader.lookup(self.server, 'REG_A'))
        self.load([row(age=301)])
        self.assertIsNone(reader.lookup(self.server, 'REG_A'))

    def test_database_failure_discards_snapshot_and_does_not_leak_exception(self):
        self.load()
        logger = MagicMock()
        with patch.object(reader, 'fetch_rows', side_effect=RuntimeError('private-password')):
            self.assertFalse(reader.refresh(logger))
        self.assertIsNone(reader.lookup(self.server, 'REG_A'))
        self.assertNotIn('private-password', str(logger.warning.call_args_list))
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['modo'], 'indisponivel_fallback_local')

    def test_invalid_or_conflicting_rows_are_rejected(self):
        bad = list(row())
        bad[3] = NOW + timedelta(seconds=5)
        for rows in ([], [tuple(bad)], [row(), row()], [row(), row(address='192.0.2.2')]):
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                reader.prepare_rows(rows, NOW)

    def test_inconclusive_preserves_last_confirmation_and_error(self):
        data = list(row(age=40, status='offline'))
        data[3] = NOW - timedelta(seconds=5)
        data[4] = False
        data[8] = 'erro_execucao_ping'
        self.load([tuple(data)])
        observation = reader.lookup(self.server, 'REG_A')
        self.assertEqual(observation['status'], 'offline')
        self.assertFalse(observation['coleta_status_confirmada'])
        self.assertIsNone(observation['coletado_em'])
        self.assertEqual(observation['ultima_verificacao'], data[6].isoformat())

    def test_sql_query_is_read_only_scoped_to_active_matching_catalog(self):
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch('services.operational_postgres._identity'):
            cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchall.return_value = [row()]
            self.assertEqual(reader.fetch_rows(), [row()])
            connect.assert_called_once_with(read_only=True)
            calls = cursor.execute.call_args_list
            self.assertIn('READ ONLY', calls[0].args[0])
            self.assertIn('statement_timeout', calls[1].args[0])
            sql = calls[2].args[0]
            for clause in ('s.ip=c.ip', 'c.presente_na_captura', 's.presente_no_snapshot',
                           's.ativo IS DISTINCT FROM FALSE', 'r.presente_no_cadastro'):
                self.assertIn(clause, sql)

    def test_status_export_is_aggregate_only(self):
        self.load()
        raw = reader.STATUS_PATH.read_text()
        for private in ('REG_A', 'same-id', '192.0.2.1', 'password'):
            self.assertNotIn(private, raw)
        self.assertEqual(json.loads(raw)['servidores'], 1)

    def observation(self, **changes):
        result = next(iter(reader.prepare_rows([row()], NOW).values()))
        result.update(changes)
        return result

    def test_local_newer_or_same_attempt_always_wins_including_conflicts(self):
        local = self.observation(status='offline')
        database = self.observation()
        self.assertIs(shared._prefer_newer_observation(local, database), local)
        database['tentativa_em'] = (NOW - timedelta(seconds=10)).isoformat()
        self.assertIs(shared._prefer_newer_observation(local, database), local)

    def test_same_evidence_can_read_database_without_changing_output(self):
        local = self.observation()
        database = dict(local)
        self.assertIs(shared._prefer_newer_observation(local, database), database)
        with patch.object(shared, 'read_observation', return_value=local), patch.object(reader, 'lookup', return_value=None):
            before = shared.project(self.server, regional='REG_A')
        with patch.object(shared, 'read_observation', return_value=local), patch.object(reader, 'lookup', return_value=database):
            after = shared.project(self.server, regional='REG_A')
        self.assertEqual(before, after)

    def test_first_inconclusive_does_not_erase_legacy_confirmation_or_response(self):
        raw = list(row())
        raw[4:] = [False, None, None, None, 'erro_execucao_ping']
        database = next(iter(reader.prepare_rows([tuple(raw)], NOW).values()))
        self.assertNotIn('ultima_verificacao', database)
        self.assertNotIn('tempo_resposta', database)
        server = dict(self.server, ultima_verificacao='2026-12-01T10:00:00+00:00', tempo_resposta=0.5)
        with patch.object(shared, 'read_observation', return_value=dict(database)), patch.object(reader, 'lookup', return_value=None):
            before = shared.project(server)
        with patch.object(shared, 'read_observation', return_value=dict(database)), patch.object(reader, 'lookup', return_value=database):
            after = shared.project(server)
        self.assertEqual(before, after)
        self.assertEqual(after['ultima_verificacao'], server['ultima_verificacao'])
        self.assertEqual(after['tempo_resposta'], 0.5)

    def test_map_and_regional_card_pass_context_without_exposing_credentials(self):
        import ast
        root = Path(__file__).resolve().parents[2]
        tree = ast.parse((root / 'web_config.py').read_text(encoding='utf-8-sig'))
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'_mapa_servidor_tempo_real', '_servidor_para_exibicao'}]
        for node in nodes:
            node.decorator_list = []
        namespace = {'server_connectivity': shared}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<projection>', 'exec'), namespace)
        with patch.object(shared, 'read_observation', return_value=None), patch.object(reader, 'lookup', return_value=None) as lookup:
            for name in ('_mapa_servidor_tempo_real', '_servidor_para_exibicao'):
                namespace[name](self.server, 'REG_A')
            self.assertEqual([call.args[1] for call in lookup.call_args_list], ['REG_A', 'REG_A'])

    def test_newer_database_cannot_regress_confirmed_evidence(self):
        local = self.observation()
        database = self.observation(tentativa_em=NOW.isoformat(),
                                    ultima_verificacao=(NOW - timedelta(seconds=20)).isoformat())
        self.assertIs(shared._prefer_newer_observation(local, database), local)
        database['ultima_verificacao'] = local['ultima_verificacao']
        database['status'] = 'offline'
        self.assertIs(shared._prefer_newer_observation(local, database), local)

    def test_newer_database_overlay_preserves_identity_and_maintenance(self):
        local = self.observation()
        database = self.observation(tentativa_em=NOW.isoformat(), ultima_verificacao=NOW.isoformat(),
                                    coletado_em=NOW.isoformat(), status='offline')
        for fields in ({}, {'status': 'maintenance', 'em_manutencao': True}, {'status': 'inativo', 'ativo': False}):
            server = dict(self.server, **fields)
            with patch.object(shared, 'read_observation', return_value=local), \
                    patch.object(reader, 'lookup', return_value=database) as lookup:
                result = shared.project(server, regional='REG_A')
            self.assertEqual(result['status'], fields.get('status', 'offline'))
            self.assertEqual(result['id'], server['id'])
            self.assertEqual(result['ip'], server['ip'])
            lookup.assert_called_once()
            self.assertEqual(lookup.call_args.args[1], 'REG_A')
            self.assertEqual(lookup.call_args.args[0]['id'], server['id'])

    def test_unavailable_reader_gives_identical_local_projection(self):
        local = self.observation()
        with patch.object(shared, 'read_observation', return_value=local), patch.object(reader, 'lookup', return_value=None):
            result = shared.project(self.server)
        self.assertEqual(result['status'], 'online')
        self.assertEqual(result['ultima_verificacao'], local['ultima_verificacao'])
        self.assertEqual(result['coleta_status_origem'], 'icmp_ping')


if __name__ == '__main__':
    unittest.main()
