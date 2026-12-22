"""Automatic RF cycle checks: committed baseline, advancing source, fallback and expiry."""

from copy import deepcopy
from datetime import timedelta
import json
import unittest
from unittest.mock import patch

from services import ap_radio_reader as reader
from services import operational_ap_radios as shadow
from services import operational_postgres
from scripts.database import audit_ap_radio_reader as audit
from tests.unit import ap_radio_reader_test as fixtures


class ApRadioCycleReaderTest(unittest.TestCase):
    setUp = fixtures.ApRadioReaderTest.setUp
    prepare = fixtures.ApRadioReaderTest.prepare
    enable = fixtures.ApRadioReaderTest.enable

    def confirmed(self, catalog):
        path = self.config.parent / 'internal/confirmed.json'
        context = patch.object(shadow, 'READ_PUBLICATION_PATH', path)
        context.start()
        self.addCleanup(context.stop)
        shadow.save_read_publication(catalog)
        return path

    def refresh(self, catalog):
        with patch.object(reader, '_state', return_value=fixtures.fixtures.state(catalog, marker=True)), \
                patch.object(reader, 'destination_status', return_value=self.destination), \
                patch.object(operational_postgres, '_identity'), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            success = reader.refresh()
        if success or connect.called:
            connect.assert_called_once_with(read_only=True)
        return success

    def validate(self, source):
        source = deepcopy(source)
        source['aps'][0]['site'] = 'PRIVATE_NAME'
        for surface in reader.READ_SURFACES:
            reader.validate_catalog(source, {'REG_ONLY': {}}, lambda regions, name: 'REG_ONLY',
                                    audit_surface=surface)

    def test_advancing_or_unavailable_live_json_does_not_invalidate_the_committed_sql_baseline(self):
        self.enable()
        self.confirmed(self.catalog)
        live = self.config.parent / 'unifi.json'
        live.write_bytes(b'invalid-latest-source')
        with patch.object(shadow, 'SOURCE_PATH', live), patch.object(shadow, 'read_current_catalog') as read:
            self.assertTrue(self.refresh(self.catalog))
        read.assert_not_called()
        self.assertEqual(reader._snapshot['sincronizado_em'], self.state[1][0].isoformat())
        self.assertEqual(next(iter(reader._snapshot['aps'].values()))['medido_em'], None)

    def test_all_six_surfaces_fall_back_for_a_newer_receipt_then_recover_on_next_committed_cycle(self):
        self.enable()
        self.confirmed(self.catalog)
        self.assertTrue(self.refresh(self.catalog))
        newer_source = fixtures.fixtures.updated()
        newer = fixtures.fixtures.build(newer_source, minutes=1)
        self.validate(newer_source)
        for item in reader.read_audit_snapshot()['por_superficie'].values():
            self.assertEqual(item['fontes'], {'postgresql': 0, 'cache_local': 1})
        self.assertIsNotNone(reader._snapshot)
        shadow.save_read_publication(newer)
        self.assertTrue(self.refresh(newer))
        self.validate(newer_source)
        for item in reader.read_audit_snapshot()['por_superficie'].values():
            self.assertEqual(item['fontes'], {'postgresql': 1, 'cache_local': 1})
        self.assertEqual(len(reader.read_audit_snapshot()['por_superficie']), 6)

    def test_commit_publication_gap_rejects_old_file_and_recovers_without_accepting_mixed_cycles(self):
        self.enable()
        self.confirmed(self.catalog)
        self.assertTrue(self.refresh(self.catalog))
        newer = fixtures.fixtures.build(fixtures.fixtures.updated(), minutes=1)
        self.assertFalse(self.refresh(newer))
        self.assertIsNone(reader._snapshot)
        shadow.save_read_publication(newer)
        self.assertTrue(self.refresh(newer))

    def test_expired_sql_marker_cannot_be_made_fresh_by_refreshing_memory_or_recapturing_same_content(self):
        self.enable()
        self.confirmed(self.catalog)
        expired_now = fixtures.fixtures.NOW + timedelta(seconds=reader.PUBLICATION_MAX_AGE_SECONDS + 1)
        with patch.object(reader, '_now', return_value=expired_now):
            self.assertFalse(self.refresh(self.catalog))
            fresh_capture = fixtures.fixtures.build(minutes=11)
            shadow.save_read_publication(fresh_capture)
            self.assertFalse(self.refresh(self.catalog))
        self.assertIsNone(reader._snapshot)
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['diagnostico'], 'publicacao_expirada')

    def test_missing_or_corrupted_baseline_never_falls_back_to_live_json_and_reports_only_safe_diagnostics(self):
        self.enable()
        path = self.confirmed(self.catalog)
        for raw in (b'{}', b'SECRET_INVALID'):
            path.write_bytes(raw)
            with patch.object(shadow, 'read_current_catalog') as live:
                self.assertFalse(self.refresh(self.catalog))
            live.assert_not_called()
            status = reader.STATUS_PATH.read_text()
            self.assertNotIn('SECRET', status)
            self.assertNotIn('PRIVATE', status)
        path.unlink()
        self.assertFalse(self.refresh(self.catalog))

    def test_audit_makes_baseline_scope_explicit_without_claiming_latest_json_equality(self):
        import io
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result['base_conferencia'], 'captura_confirmada_no_sql')
        self.assertTrue(result['equivalencia_com_json_mais_recente_nao_afirmada'])
        self.assertFalse(result['postgresql_acessado'])


if __name__ == '__main__':
    unittest.main()
