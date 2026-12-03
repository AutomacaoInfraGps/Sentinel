from pathlib import Path
import tempfile
import unittest

from alertad_v2.mailbox import CommandMailbox
from alertad_v2.directory_tasks import DirectoryTasks
from tests.test_capture_journal import NOW
from tests.test_directory_tasks import Reader


class MailboxTests(unittest.TestCase):
    def test_request_survives_restart_and_manual_query_never_plans_notices(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with CommandMailbox(root/'commands.db',create=True) as mailbox, DirectoryTasks(root/'directory.db') as tasks:
                tasks.sync_accounts(('service-a',))
                mailbox.touch(('service-a',),now=NOW)
                request=mailbox.request(('service-a',),now=NOW)
                self.assertEqual(mailbox.request(('service-a',),now=NOW)['id'],request['id'])
                mailbox.consume(tasks,now=NOW)
            with CommandMailbox(root/'commands.db') as mailbox, DirectoryTasks(root/'directory.db') as tasks:
                reader=Reader()
                mailbox.consume(tasks,now=NOW)
                tasks.run_due(reader,now=NOW)
                mailbox.consume(tasks,now=NOW)
                self.assertEqual(mailbox.status(request['id'],now=NOW)['status'],'done')
                self.assertEqual(len(reader.calls),1)
                self.assertEqual(tasks.notices(),())

    def test_client_does_not_create_mailbox_or_accept_partial_worker_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'commands.db'
            with self.assertRaises(FileNotFoundError):
                CommandMailbox(path)
            self.assertFalse(path.exists())
            with CommandMailbox(path,create=True) as mailbox:
                mailbox.touch(('service-a',),now=NOW)
                self.assertEqual(mailbox.request(('service-a','service-b'),now=NOW)['status'],'unavailable')
