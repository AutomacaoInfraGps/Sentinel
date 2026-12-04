from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from sofia import audit


class SofiaAuditTest(unittest.TestCase):
    def setUp(self):
        audit.close_audit_log()
        self.folder = TemporaryDirectory()
        self.path = Path(self.folder.name) / 'logs' / 'audit.jsonl'
        self.path_patch = patch.object(audit, '_AUDIT_PATH', self.path)
        self.path_patch.start()

    def tearDown(self):
        audit.close_audit_log()
        self.path_patch.stop()
        self.folder.cleanup()

    def write(self, detail='ok'):
        audit.registrar_evento_sofia(usuario='service:n8n', acao='service:authenticate',
                                    status='sucesso', tamanho_mensagem=0, detalhe=detail)

    def records(self, path=None):
        return [json.loads(line) for line in (path or self.path).read_text(encoding='utf-8').splitlines()]

    def test_reuses_handle_but_every_record_is_visible_before_return(self):
        with patch.object(audit, '_open_append_stream', wraps=audit._open_append_stream) as opened:
            for i in range(5):
                self.write(str(i))
                self.assertEqual(len(self.records()), i + 1)
            opened.assert_called_once_with(self.path.absolute())
        self.assertFalse(audit._AUDIT_STREAM.closed)
        audit.close_audit_log()
        self.assertIsNone(audit._AUDIT_STREAM)
        self.assertEqual(len(self.records()), 5)

    def test_rotation_reopens_new_file_without_losing_old_events(self):
        self.write('before')
        archive = self.path.with_suffix('.archive')
        self.path.rename(archive)
        self.write('after')
        self.assertEqual([item['detalhe'] for item in self.records(archive)], ['before'])
        self.assertEqual([item['detalhe'] for item in self.records()], ['after'])

    def test_replacement_at_same_path_reopens_new_file(self):
        self.write('before')
        archive = self.path.with_suffix('.archive')
        self.path.rename(archive)
        self.path.write_text('', encoding='utf-8')
        self.write('after')
        self.assertEqual([item['detalhe'] for item in self.records()], ['after'])

    def test_concurrent_threads_keep_complete_unique_records(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: self.write(str(i)), range(100)))
        records = self.records()
        self.assertEqual(len(records), 100)
        self.assertEqual({item['detalhe'] for item in records}, {str(i) for i in range(100)})

    def test_maintains_schema_utf8_and_detail_limit(self):
        self.write('a\u00e7\u00e3o ' * 100)
        event = self.records()[0]
        self.assertEqual(set(event), {'timestamp', 'usuario', 'acao', 'status',
                                     'tamanho_mensagem', 'endereco_remoto', 'detalhe'})
        self.assertEqual(len(event['detalhe']), 160)
        self.assertTrue(event['detalhe'].startswith('a\u00e7\u00e3o'))

    def test_open_failure_propagates_and_next_call_can_recover(self):
        with patch.object(audit, '_open_append_stream', side_effect=OSError('denied')):
            with self.assertRaises(OSError):
                self.write()
        self.write('recovered')
        self.assertEqual(len(self.records()), 1)

    def test_flush_failure_propagates_and_discards_handle(self):
        self.path.parent.mkdir()
        stream = self.path.open('a', encoding='utf-8')
        wrapped = Mock(wraps=stream)
        wrapped.flush.side_effect = OSError('flush failed')
        with patch.object(audit, '_open_append_stream', return_value=wrapped):
            with self.assertRaises(OSError):
                self.write()
        self.assertIsNone(audit._AUDIT_STREAM)
        self.assertTrue(stream.closed)


if __name__ == '__main__':
    unittest.main()
