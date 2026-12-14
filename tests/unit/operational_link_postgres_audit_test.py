"""Sanitized read-only audit distinguishes current links from retained observations."""

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_link_postgres as audit
from scripts.database.import_link_catalog import build_link_catalog
from services.operational_link_postgres import prepare_link_snapshot, _row_digest


NOW = datetime(2026, 12, 8, 14, tzinfo=timezone.utc)


def record(identifier='LINK_PRIVATE', **changes):
    return {
        'id': identifier, 'nome': 'NAME_PRIVATE', 'interface_monitorada': identifier,
        'fortigate_host': '192.0.2.1', 'fortigate_porta': 443, 'ip': '198.51.100.1',
        'status': 'online', 'ativo': True, 'origem_sync': 'fortimanager_config+proxy_monitor',
        'modo_verificacao': 'monitor_zabbix_packet_loss', 'packet_loss_percent': 0,
        'ultima_verificacao': '2026-12-08T10:00:00', 'coletado_em': '2026-12-08T13:00:00Z',
        'coleta_status_confirmada': True, 'coleta_status_origem': 'sdwan_monitor',
        'password': 'SECRET_PRIVATE', **changes,
    }


def payload(records):
    return {'regionais': {'REG_A': {'links_internet_auto': records, 'links': [{'id': 'LEGACY_PRIVATE'}]}}}


def encode(value):
    return json.dumps(value).encode()


class LinkPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        isolate = patch('services.regional_structure_storage.enabled', return_value=False)
        isolate.start()
        self.addCleanup(isolate.stop)
        self.publication = prepare_link_snapshot(payload([record()]), NOW)
        self.rows = [(*row, True) for row in self.publication.rows]
        self.markers = [(*row[:2], row[22], _row_digest(row)) for row in self.publication.rows]
        self.catalog = build_link_catalog(encode(payload([record()])), 'America/Sao_Paulo')

    def compare(self, *, publication=None, rows=None, markers=None, catalog=None, confirmed=None):
        return audit.compare_rows(
            publication or self.publication, self.rows if rows is None else rows,
            self.markers if markers is None else markers, (catalog or self.catalog).rows,
            self.publication.rows if confirmed is None else confirmed)

    def test_exact_publication_matches_sql_and_current_confirmed_projection(self):
        result = self.compare()
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['comparacao_publicacao_banco']['linhas_integralmente_iguais'], 1)
        self.assertEqual(result['comparacao_confirmados_atuais_publicacao']['linhas_integralmente_iguais'], 1)
        self.assertFalse(result['fontes_e_banco_capturados_atomicamente'])
        for private in ('LINK_PRIVATE', 'NAME_PRIVATE', 'SECRET_PRIVATE', '192.0.2.1', '198.51.100.1'):
            self.assertNotIn(private, json.dumps(result))

    def test_current_unconfirmed_removed_and_bootstrap_rows_are_separated_without_deletion(self):
        retained = record('RETAINED', coletado_em='2026-11-18T12:00:00Z')
        removed = record('REMOVED')
        publication = prepare_link_snapshot(payload([record(), retained, removed]), NOW)
        current = [record(), record('RETAINED', coleta_status_confirmada=False,
                                    coletado_em=None, modo_verificacao='fortimanager_device_offline', status='offline'),
                   record('NO_OBSERVATION', coleta_status_confirmada=False, coletado_em=None)]
        catalog = build_link_catalog(encode(payload(current)), 'America/Sao_Paulo')
        bootstrap = build_link_catalog(encode(payload([record('BOOTSTRAP', coletado_em=None)])), 'UTC').rows[0]
        rows = [(*row, True) for row in publication.rows] + [(*bootstrap, None, True)]
        markers = [(*row[:2], row[22], _row_digest(row)) for row in publication.rows]
        result = self.compare(publication=publication, rows=rows, markers=markers, catalog=catalog)
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['links_no_catalogo_atual'], 3)
        self.assertEqual(result['links_atuais_sem_coleta_confirmada'], 2)
        self.assertEqual(result['links_presentes_no_banco'], 4)
        self.assertEqual(result['links_presentes_sql_sem_coleta_explicita'], 1)
        self.assertEqual(result['publicados_fora_do_catalogo_atual'], 1)
        self.assertEqual(result['observacoes_preservadas_de_atuais_sem_coleta_confirmada'], 1)
        self.assertEqual(result['atuais_sem_observacao_na_publicacao'], 1)
        self.assertEqual(result['sql_presente_fora_da_publicacao'], 1)
        self.assertEqual(result['sql_presente_fora_do_catalogo_atual'], 2)

    def test_same_collection_state_and_metric_conflicts_are_reported_by_field(self):
        for index, value in ((12, 'offline'), (15, 'sla'), (16, 'dead'), (20, 100), (24, 'proxy_interface')):
            changed = list(self.rows[0])
            changed[index] = value
            with self.subTest(index=index):
                result = self.compare(rows=[tuple(changed)])
                comparison = result['comparacao_publicacao_banco']
                self.assertEqual(comparison['conflito_na_mesma_coleta'], 1)
                self.assertEqual(comparison['divergencias_por_campo'], {audit.FIELDS[index]: 1})
                self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_newer_and_older_sql_observations_are_not_silently_accepted(self):
        for delta, category in ((-1, 'origem_mais_nova'), (1, 'destino_mais_novo')):
            row = list(self.rows[0])
            row[21] += timedelta(seconds=delta)
            row[22] += timedelta(seconds=delta)
            result = self.compare(rows=[tuple(row)])
            self.assertEqual(result['comparacao_publicacao_banco'][category], 1)
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_binding_metadata_and_missing_rows_are_independent_from_markers(self):
        changed = list(self.rows[0])
        changed[3] = 'OTHER_INTERFACE'
        result = self.compare(rows=[tuple(changed)])
        self.assertEqual(result['marcadores_pendentes_ou_divergentes'], 0)
        self.assertEqual(result['comparacao_publicacao_banco']['cadastro_divergente'], 1)
        self.assertFalse(result['conteudo_publicado_confere_com_sql'])
        historical = self.compare(rows=[(*self.publication.rows[0], False)])
        self.assertEqual(historical['registros_sql_nao_presentes_preservados'], 1)
        self.assertEqual(historical['comparacao_publicacao_banco']['ausentes_no_destino'], 1)

    def test_host_prefix_normalization_does_not_erase_network_mask_differences(self):
        row = list(self.rows[0])
        row[9] += '/32'
        self.assertTrue(self.compare(rows=[tuple(row)])['conteudo_publicado_confere_com_sql'])
        row[9] = '198.51.100.1/24'
        self.assertEqual(self.compare(rows=[tuple(row)])['comparacao_publicacao_banco']['divergencias_por_campo'], {'ip': 1})

    def test_duplicate_ids_invalid_presence_naive_clocks_and_bad_markers_are_rejected(self):
        row = list(self.rows[0])
        row[22] = row[22].replace(tzinfo=None)
        for rows, markers in ((self.rows * 2, self.markers), ([tuple(row)], self.markers),
                              ([(*self.publication.rows[0], 1)], self.markers),
                              (self.rows, self.markers * 2), (self.rows, [('REG_A', 'X', NOW, 'PRIVATE')])):
            with self.subTest(rows=rows, markers=markers), self.assertRaises(ValueError):
                self.compare(rows=rows, markers=markers)

    def test_digest_and_collection_time_must_both_match_marker(self):
        for markers in ([], [('REG_A', 'LINK_PRIVATE', NOW, self.markers[0][3])],
                        [('REG_A', 'LINK_PRIVATE', self.markers[0][2], '0' * 64)]):
            result = self.compare(markers=markers)
            self.assertEqual(result['marcadores_pendentes_ou_divergentes'], 1)
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_collection_absent_is_unknown_not_inferred_from_status_or_save_time(self):
        row = list(self.rows[0])
        row[22] = None
        result = self.compare(rows=[tuple(row)], confirmed=())
        self.assertEqual(result['links_presentes_sql_sem_coleta_explicita'], 1)
        self.assertEqual(result['comparacao_publicacao_banco']['sem_horario_comparavel'], 1)
        self.assertEqual(result['links_atuais_com_coleta_confirmada'], 0)

    def test_current_catalog_can_advance_between_reads_without_changing_old_evidence(self):
        newer = prepare_link_snapshot(payload([record(coletado_em='2026-12-08T13:01:00Z')]), NOW)
        result = self.compare(confirmed=newer.rows)
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['comparacao_confirmados_atuais_publicacao']['origem_mais_nova'], 1)
        self.assertFalse(result['fontes_e_banco_capturados_atomicamente'])

    def test_same_id_and_ip_in_distinct_regions_are_never_merged(self):
        data = payload([record()])
        data['regionais']['REG_B'] = {'links_internet_auto': [record()]}
        publication = prepare_link_snapshot(data, NOW)
        catalog = build_link_catalog(encode(data), 'UTC')
        result = self.compare(
            publication=publication, rows=[(*row, True) for row in publication.rows],
            markers=[(*row[:2], row[22], _row_digest(row)) for row in publication.rows],
            catalog=catalog, confirmed=publication.rows)
        self.assertEqual(result['links_presentes_no_banco'], 2)
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])

    def test_ipv6_host_prefix_is_normalized_but_subnet_is_preserved(self):
        publication = prepare_link_snapshot(payload([record(ip='2001:db8::1')]), NOW)
        catalog = build_link_catalog(encode(payload([record(ip='2001:db8::1')])), 'UTC')
        row = list(publication.rows[0])
        row[9] = '2001:db8::1/128'
        result = self.compare(
            publication=publication, rows=[(*row, True)],
            markers=[(*publication.rows[0][:2], publication.rows[0][22], _row_digest(publication.rows[0]))],
            catalog=catalog, confirmed=publication.rows)
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(audit._ip('2001:db8::1/64'), '2001:db8::1/64')

    def test_inspection_uses_one_read_only_transaction_and_bounded_selects(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.side_effect = [self.rows, self.markers]
        with patch.object(audit, '_identity') as identity:
            result = audit.inspect_rows(connection, self.publication, self.catalog.rows, self.publication.rows)
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        identity.assert_called_once_with(cursor)
        sql = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(sql[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn("SET LOCAL statement_timeout='5s'", sql)
        self.assertEqual(sum(statement.startswith('SELECT') for statement in sql), 2)
        self.assertIn('ip::text', sql[2])
        self.assertTrue(all(statement.startswith(('SET', 'SELECT')) for statement in sql))

    def test_cli_guard_precedes_files_credentials_and_sql_and_sanitizes_failures(self):
        for machine, mode in (('OTHER', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'prodution')):
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'load_link_publication') as load, \
                    patch.object(audit, 'connect_collector') as connect, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
            load.assert_not_called()
            connect.assert_not_called()
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(audit, 'load_link_publication', side_effect=OSError('SECRET_PRIVATE')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 1)
        self.assertNotIn('SECRET_PRIVATE', output.getvalue())

    def test_cli_uses_flags_not_just_explicit_time_for_current_confirmations(self):
        with tempfile.TemporaryDirectory() as folder:
            catalog = Path(folder) / 'catalog.json'
            catalog.write_bytes(encode(payload([record(coleta_status_confirmada=False)])))
            for confirmed in (False, True):
                catalog.write_bytes(encode(payload([record(coleta_status_confirmada=confirmed)])))
                with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                        patch.object(audit, 'CATALOG_PATH', catalog), \
                        patch.object(audit, 'load_link_publication', return_value=self.publication), \
                        patch.object(audit, 'connect_collector') as connect, \
                        patch.object(audit, 'inspect_rows', return_value={}) as inspect, \
                        patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertEqual(audit.main([]), 0)
                connect.assert_called_once_with(read_only=True)
                self.assertEqual(len(inspect.call_args.args[3]), int(confirmed))
                result = json.loads(output.getvalue())
                self.assertFalse(result['arquivos_modificados'])
                self.assertFalse(result['leitura_das_telas_alterada'])
                self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
