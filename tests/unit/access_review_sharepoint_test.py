"""Publicação mensal sem rede, credenciais ou acesso ao SharePoint real."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from services.access_review_v1 import sharepoint_publication as sp
from services.access_review_v1.attribution import monthly_attribution, manual_attribution
from services.access_review_v1.documents import approve_documents
from services.access_review_v1.persistence import JobStore
from services.access_review_v1.storage import document_directory


class SharePointTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.identifier = str(uuid4())
        self.config = self.root / 'config/sharepoint.json'
        self.config.parent.mkdir()
        self.config.write_text(json.dumps(dict(enabled=True, site_url='https://example.sharepoint.com/sites/Test',
                                               folder_path='Shared Documents/Revisoes')), encoding='utf-8')
        self.context = monthly_attribution()
        self.store = JobStore(self.root)
        self.job = dict(id=self.identifier, created_at=time.time(), status='completed',
                        meta=dict(attribution=self.context, outcome='warning', events=[]))
        self.store.save(self.job)
        self.source = self.root / 'dados/execucoes/ServidoresWindows/Revisao-Acessos-AD.docx'
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b'SYNTHETIC_DOCUMENT')
        approve_documents(self.root, 'windows', [self.source], self.identifier,
                          attribution=self.context, created_at=self.job['created_at'])

    def prepare(self):
        return sp.prepare(self.identifier, self.root)

    def test_only_registered_documents_are_staged_without_touching_local_documents(self):
        (self.source.parent / 'secret.json').write_text('SYNTHETIC_NOT_FOR_UPLOAD')
        plan = self.prepare()
        self.assertEqual(len(plan['files']), 1)
        item = plan['files'][0]
        self.assertEqual(Path(item['local_path']).read_bytes(), b'SYNTHETIC_DOCUMENT')
        self.assertIn('/Servidores Windows', item['folder'])
        self.assertIn(self.identifier.replace('-', ''), item['name'])
        self.assertTrue(self.source.exists())
        self.assertEqual(self.store.get(self.identifier)['meta']['outcome'], 'warning')

    def test_missing_or_disabled_config_has_no_side_effect(self):
        self.config.unlink()
        self.assertEqual(self.prepare()['state'], 'disabled')
        self.assertFalse((self.root / 'runtime/sharepoint').exists())

    def test_manual_running_and_failed_jobs_are_rejected(self):
        for state, attribution in [('running', self.context), ('failed', self.context),
                                   ('completed', manual_attribution('synthetic'))]:
            with self.subTest(state=state, attribution=attribution):
                self.job.update(status=state)
                self.job['meta']['attribution'] = attribution
                self.store.save(self.job)
                with self.assertRaises(sp.PublicationError):
                    self.prepare()

    def test_changed_published_document_is_rejected(self):
        registry = document_directory(self.root, self.identifier) / 'manifest.json'
        record = json.loads(registry.read_text(encoding='utf-8'))
        published = self.root / next(iter(record['documents'].values()))['path']
        published.write_bytes(b'CHANGED_DOCUMENT')
        with self.assertRaises(sp.PublicationError):
            self.prepare()

    def test_resume_returns_same_plan_and_does_not_reset_confirmations(self):
        plan = self.prepare()
        item = plan['files'][0]
        verified = Path(item['local_path']).with_suffix('.verified')
        verified.write_bytes(b'SYNTHETIC_DOCUMENT')
        sp.confirm(self.identifier, item['id'], verified, self.root)
        resumed = self.prepare()
        self.assertEqual(resumed['state'], 'confirmed')
        self.assertEqual(resumed['files'][0]['state'], 'confirmed')
        self.assertFalse(verified.exists())
        self.assertTrue(self.source.exists())

    def test_wrong_download_and_external_receipt_cannot_confirm_upload(self):
        item = self.prepare()['files'][0]
        verified = Path(item['local_path']).with_suffix('.verified')
        verified.write_bytes(b'WRONG')
        with self.assertRaises(sp.PublicationError):
            sp.confirm(self.identifier, item['id'], verified, self.root)
        other = self.root / 'external.docx'
        other.write_bytes(b'SYNTHETIC_DOCUMENT')
        with self.assertRaises(sp.PublicationError):
            sp.confirm(self.identifier, item['id'], other, self.root)
        self.assertEqual(self.prepare()['state'], 'pending')

    def test_destination_change_and_snapshot_change_are_rejected_on_retry(self):
        item = self.prepare()['files'][0]
        config = json.loads(self.config.read_text())
        config['folder_path'] = 'Shared Documents/Other'
        self.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(sp.PublicationError, 'DESTINATION_CHANGED'):
            self.prepare()
        config['folder_path'] = 'Shared Documents/Revisoes'
        self.config.write_text(json.dumps(config))
        Path(item['local_path']).write_bytes(b'CHANGED')
        with self.assertRaisesRegex(sp.PublicationError, 'INTEGRITY'):
            self.prepare()

    def test_signed_urls_http_and_folder_traversal_are_not_accepted(self):
        config = json.loads(self.config.read_text())
        for field, value in [('site_url', 'http://example.sharepoint.com/sites/Test'),
                             ('site_url', 'https://example.sharepoint.com/sites/Test?sig=SYNTHETIC'),
                             ('site_url', 'https://example.sharepoint.com.evil.test/'),
                             ('folder_path', 'Shared Documents/../Elsewhere')]:
            with self.subTest(field=field, value=value):
                changed = dict(config, **{field: value})
                self.config.write_text(json.dumps(changed))
                with self.assertRaises(sp.PublicationError):
                    self.prepare()

    def test_preparation_failure_keeps_collection_result_and_logs_warning(self):
        with patch.object(sp, 'prepare', side_effect=OSError('SYNTHETIC_PRIVATE')):
            self.assertIsNone(sp.queue_if_enabled(self.identifier, self.root))
        job = self.store.get(self.identifier)
        self.assertEqual(job['status'], 'completed')
        self.assertIn('SHAREPOINT_UPLOAD_PENDING', job['meta']['events'][-1]['message'])
        self.assertNotIn('SYNTHETIC_PRIVATE', job['meta']['events'][-1]['message'])

    def test_event_failure_does_not_turn_finished_collection_into_failure(self):
        with patch.object(sp, 'prepare', side_effect=OSError()), patch.object(sp, 'pending', side_effect=OSError()):
            self.assertIsNone(sp.queue_if_enabled(self.identifier, self.root))

    def test_monthly_pad_creates_outbox_after_collection_and_preserves_warning_code(self):
        from services.access_review_v1.run_monthly import execute_inside_pad
        identifier = str(uuid4())

        def worker(execution_id, root):
            job = self.store.get(execution_id)
            approve_documents(root, 'windows', [self.source], execution_id,
                              attribution=job['meta']['attribution'], created_at=job['created_at'])
            job['status'] = 'completed'
            job['meta']['outcome'] = 'warning'
            self.store.save(job)
            return 2

        with patch('services.access_review_v1.run_monthly.monthly_audits', return_value=['windows']), \
                patch('services.access_review_v1.run_automate.execute', side_effect=worker), \
                patch('services.access_review_v1.maintenance.run'):
            self.assertEqual(execute_inside_pad(identifier, root=self.root), 2)
        self.assertEqual(sp.prepare(identifier, self.root)['state'], 'pending')
        self.assertEqual(self.store.get(identifier)['meta']['outcome'], 'warning')


if __name__ == '__main__':
    unittest.main()
