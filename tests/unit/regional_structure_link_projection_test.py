"""Exercise real link/aggregate writers with synthetic transactional state only."""

from copy import deepcopy
import unittest
from unittest.mock import MagicMock, patch

from services import operational_link_postgres as links
from services import regional_structure_repository as repository
from scripts.database.import_link_catalog import write_link_catalog
from services.regional_structure_write_guard import RegionalWriteBlocked
from tests.unit.regional_structure_repository_test import sample
from tests.unit.regional_structure_atomic_projection_test import AtomicCursor, AtomicModel
from tests.unit.regional_structure_write_guard_test import FenceCursor
from tests.unit.operational_server_shadow_test import connection
from tests.unit import operational_link_shadow_test as fixtures


def payload():
    source = sample()
    record = fixtures.record()
    record.pop('password')
    record.pop('sla_data')
    source['regionais']['REG_TESTE']['links_internet_auto'] = [record]
    return source


class LinkCursor(AtomicCursor):
    def execute(self, sql, params=None):
        if 'operacional.links_internet' not in sql and 'operacional.sincronizacoes_links' not in sql and not sql.startswith('SELECT codigo FROM'):
            return super().execute(sql, params)
        self.calls.append(sql)
        if self.fail and self.fail in sql:
            raise RuntimeError('PRIVATE DRIVER DETAIL')
        if sql.startswith('LOCK TABLE'):
            return
        if sql.startswith('SELECT codigo FROM'):
            self.result = [(code,) for code, _ in self.state['regionals'] if code in params[0]]
        elif sql == links.MARKER_SQL:
            self.result = self.state['link_markers'].get(params)
        elif sql.startswith('INSERT INTO operacional.links_internet'):
            self.state['links'][params[:2]] = params
        elif sql.startswith('SELECT count(*) FROM operacional.links_internet'):
            self.result = (int(params in self.state['links']),)
        elif sql.startswith('INSERT INTO operacional.sincronizacoes_links'):
            self.state['link_markers'][params[:2]] = params[2:]
        else:
            raise AssertionError('Unexpected SQL in link model')


class RegionalStructureLinkProjectionTest(unittest.TestCase):
    def setUp(self):
        identity = patch('services.operational_postgres._identity')
        identity.start()
        self.addCleanup(identity.stop)
        self.db = AtomicModel()
        self.db.cursor_type = LinkCursor
        self.db.state.update(links={}, link_markers={})
        self.repo = repository.RegionalStructureRepository(connection_factory=self.db.connection)

    def changed(self, **changes):
        source = payload()
        source['configuracao']['ultima_atualizacao'] = '2026-12-14T10:02:00'
        source['regionais']['REG_TESTE']['links_internet_auto'][0].update(changes)
        return source

    def test_link_and_both_catalogs_share_commit_without_artifact_or_cofre(self):
        with patch.object(links, 'save_link_publication', side_effect=AssertionError('No artifact')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            self.repo.initialize(payload())
        self.assertEqual(self.db.commits, 1)
        row = self.db.state['links'][('REG_TESTE', '1')]
        self.assertEqual(row[21], row[22])
        self.assertEqual(row[22].isoformat(), '2026-11-17T11:00:00+00:00')
        self.assertEqual(self.db.state['link_markers'][row[:2]], (row[22], links._row_digest(row)))
        self.assertEqual(sum(sql.startswith('SET TRANSACTION') for sql in self.db.calls), 1)
        self.assertTrue(self.db.calls[-1].startswith('INSERT INTO operacional.sincronizacoes_links'))
        self.assertFalse(any('DELETE' in sql or 'TRUNCATE' in sql for sql in self.db.calls))

    def test_failure_after_link_insert_reverts_aggregate_servers_and_links(self):
        self.repo.initialize(payload())
        before = deepcopy(self.db.state)
        self.db.fail = 'INSERT INTO operacional.sincronizacoes_links'
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.save(self.changed(coletado_em='2026-11-18T11:00:00Z'), expected_revision=1)
        self.assertEqual(self.db.state, before)
        self.assertEqual(self.db.rollbacks, 1)

    def test_conflicting_same_time_link_observation_reverts_aggregate(self):
        self.repo.initialize(payload())
        before = deepcopy(self.db.state)
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.save(self.changed(status='offline'), expected_revision=1)
        self.assertEqual(self.db.state, before)

    def test_newer_sql_link_is_preserved_without_freshening_old_measurement(self):
        self.repo.initialize(payload())
        before = deepcopy(self.db.state['links'])
        self.repo.save(self.changed(coletado_em='2026-11-16T11:00:00Z', status='offline'), expected_revision=1)
        self.assertEqual(self.db.state['aggregate'][1], 2)
        self.assertEqual(self.db.state['links'], before)

    def test_absent_or_unconfirmed_link_does_not_delete_history(self):
        self.repo.initialize(payload())
        for records in ([], [fixtures.record(coleta_status_confirmada=False, password=None, sla_data={})]):
            before = deepcopy(self.db.state['links'])
            source = self.changed()
            source['regionais']['REG_TESTE']['links_internet_auto'] = records
            revision = self.db.state['aggregate'][1]
            self.repo.save(source, expected_revision=revision)
            self.assertEqual(self.db.state['links'], before)

    def test_invalid_confirmed_evidence_fails_before_connection(self):
        source = self.changed(coleta_status_origem='guessed')
        with self.assertRaises(repository.RegionalStructureError) as error:
            self.repo.initialize(source)
        self.assertEqual(error.exception.code, 'dados_invalidos')
        self.assertEqual(self.db.calls, [])

    def test_legacy_link_writers_are_blocked_after_primary_initialization(self):
        snapshot = links.prepare_link_snapshot(payload(), fixtures.CAPTURE)
        for writer in (lambda conn: links.write_link_snapshot(conn, snapshot),
                       lambda conn: write_link_catalog(conn, MagicMock())):
            cursor = FenceCursor()
            with self.assertRaises(RegionalWriteBlocked):
                writer(connection(cursor))
            self.assertFalse(any(sql.startswith(('LOCK TABLE', 'INSERT', 'UPDATE')) for sql, _ in cursor.calls))

    def test_sql_mode_does_not_publish_artifact_or_enqueue_legacy_links(self):
        with patch('services.regional_structure_storage.enabled', return_value=True), \
                patch.object(links, 'save_link_publication') as save, patch.object(links, '_worker') as worker:
            self.assertFalse(links.publish_link_catalog(payload(), links.CATALOG_PATH, MagicMock()))
        save.assert_not_called()
        worker.submit.assert_not_called()

    def test_commit_failure_reverts_link_and_aggregate_state(self):
        self.repo.initialize(payload())
        before = deepcopy(self.db.state)
        self.db.commit_failure = True
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.save(self.changed(coletado_em='2026-11-18T11:00:00Z'), expected_revision=1)
        self.assertEqual(self.db.state, before)

    def test_sql_worker_discards_previously_queued_legacy_observations(self):
        worker = links.LinkShadowWorker()
        worker.pending = MagicMock()
        worker.pending.get.side_effect = [(MagicMock(), MagicMock()), SystemExit()]
        with patch.object(links, 'shadow_enabled', return_value=True), \
                patch('services.regional_structure_storage.enabled', return_value=True), \
                patch.object(links, 'connect_collector') as connect:
            with self.assertRaises(SystemExit):
                worker._run()
        connect.assert_not_called()
        worker.pending.task_done.assert_called_once()


if __name__ == '__main__':
    unittest.main()
