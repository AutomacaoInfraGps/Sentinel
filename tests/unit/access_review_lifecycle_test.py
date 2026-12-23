"""Regras de calendário, origem, retenção física e histórico em instâncias temporárias."""
from datetime import datetime, timezone
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from services.access_review_v1.attribution import manual_attribution, monthly_attribution
from services.access_review_v1.documents import approve_documents, list_document_executions, build_documents_zip
from services.access_review_v1.errors import MonthlyPriorityError, ReviewBusyError
from services.access_review_v1.maintenance import run
from services.access_review_v1.persistence import JobStore
from services.access_review_v1.run_monthly import execute_inside_pad
from services.access_review_v1.schedule import ZONE, next_occurrence, occurrence
from services.access_review_v1.storage import document_directory, collection_home


def stamp(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZONE).timestamp()


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.store = JobStore(self.root)
        self.now = stamp('2026-12-10T12:00:00')

    def job(self, trigger='manual', *, ended=None):
        identifier = str(uuid4())
        context = manual_attribution('pessoa') if trigger == 'manual' else monthly_attribution()
        return {'id':identifier,'kind':'revisao_acessos','created_at':self.now-100,
                'updated_at':ended or self.now,'status':'completed' if ended is not None else 'running',
                'message':'Teste','meta':{'attribution':context,'execution_finished_at':ended}}

    def publish(self, job):
        document = self.root/'dados/execucoes/ServidoresWindows/Revisao-Acessos-AD.docx'
        document.parent.mkdir(parents=True,exist_ok=True)
        document.write_bytes(b'documento de teste')
        approve_documents(self.root,'windows',[document],job['id'],attribution=job['meta']['attribution'],created_at=job['created_at'])
        return document_directory(self.root,job['id'])

    def test_calendar_uses_first_day_at_06_brasilia_and_rolls_month_and_year(self):
        january = datetime(2027, 1, 1, 6, tzinfo=ZONE)
        self.assertEqual(occurrence(2027, 1), january)
        self.assertEqual(january.astimezone(timezone.utc).isoformat(), '2027-01-01T09:00:00+00:00')
        self.assertEqual(next_occurrence(stamp('2026-12-31T23:59:59')), january)
        self.assertEqual(next_occurrence(stamp('2027-01-01T06:00:00')), datetime(2027, 2, 1, 6, tzinfo=ZONE))
        self.assertEqual(next_occurrence(stamp('2028-02-29T23:59:59')), datetime(2028, 3, 1, 6, tzinfo=ZONE))

    def test_fifth_day_no_longer_blocks_manual_requests(self):
        with patch('services.access_review_v1.persistence.time.time', return_value=stamp('2026-12-05T05:00:00')):
            self.assertFalse(self.store.manual_policy()['blocked'])
            self.assertIsNone(self.store.manual_policy()['warning'])
            self.assertTrue(self.store.claim(self.job()))

    def test_manual_boundary_at_0430_uses_brasilia_and_is_enforced_in_database(self):
        for hour,blocked in [('04:29:59',False),('04:30:00',True),('06:29:59',True),('06:30:00',False)]:
            with self.subTest(hour=hour), patch('services.access_review_v1.persistence.time.time',return_value=stamp('2026-12-01T'+hour)):
                job = self.job()
                if blocked:
                    with self.assertRaises(MonthlyPriorityError):
                        self.store.claim(job)
                else:
                    self.assertTrue(self.store.claim(job))
                    job['status']='completed'
                    self.store.save(job)

    def test_queue_is_also_blocked_and_monthly_can_reserve(self):
        with patch('services.access_review_v1.persistence.time.time',return_value=stamp('2026-12-01T05:00:00')):
            with self.assertRaises(MonthlyPriorityError):
                self.store.enqueue(self.job(),exclusive=True)
            monthly = self.job('monthly')
            self.assertTrue(self.store.claim(monthly))
            with self.assertRaises(ReviewBusyError):
                self.store.claim(self.job('monthly'))

    def test_existing_manual_reservation_can_be_consumed_during_window(self):
        manual = self.job()
        with patch('services.access_review_v1.persistence.time.time',return_value=stamp('2026-12-01T04:00:00')):
            self.store.claim(manual)
        with patch('services.access_review_v1.persistence.time.time',return_value=stamp('2026-12-01T05:00:00')):
            self.assertFalse(self.store.claim(manual))

    def test_finished_monthly_releases_window_but_unconfirmed_origin_does_not(self):
        monthly = self.job('monthly',ended=self.now)
        self.store.save(monthly)
        with patch('services.access_review_v1.persistence.time.time',return_value=stamp('2026-12-01T06:10:00')):
            self.assertTrue(self.store.manual_policy()['blocked'])
            monthly['meta']['scheduled_for']=occurrence(2026,12).isoformat()
            self.store.save(monthly)
            self.assertFalse(self.store.manual_policy()['blocked'])

    def test_priority_deadline_includes_configured_grace_and_month_rollover(self):
        config=self.root/'config/auditorias.json'
        config.parent.mkdir()
        config.write_text(json.dumps({'areas':['windows'],'automate_stop_grace_seconds':300}))
        manual=self.job()
        with patch('services.access_review_v1.persistence.time.time',return_value=stamp('2026-12-01T04:00:00')):
            self.store.claim(manual)
        self.assertEqual(manual['meta']['manual_stop_before'],stamp('2026-12-01T05:54:00'))
        self.assertEqual(next_occurrence(stamp('2026-12-31T22:00:00')),occurrence(2027,1))

    def test_monthly_inside_pad_reserves_trusted_origin_without_http_and_blocks_manual(self):
        identifier=str(uuid4())
        config = self.root / 'config/auditorias.json'
        config.parent.mkdir()
        config.write_text(json.dumps({'areas': ['windows', 'linux', 'admanager', 'firewalls']}))
        def worker(execution,root):
            current=JobStore(root).get(execution)
            self.assertEqual(current['meta']['attribution'],monthly_attribution())
            self.assertEqual(current['meta']['_automate']['state'],'dispatched')
            self.assertEqual(current['meta']['audits'], ['windows', 'linux', 'admanager', 'firewalls'])
            with self.assertRaises(ReviewBusyError):
                JobStore(root).claim(self.job())
            current.update(status='completed',updated_at=self.now)
            current['meta']['execution_finished_at']=self.now
            JobStore(root).save(current)
            return 0
        with patch('services.access_review_v1.run_automate.execute',side_effect=worker), \
             patch('services.access_review_v1.automate.trigger') as http:
            self.assertEqual(execute_inside_pad(identifier,root=self.root),0)
            http.assert_not_called()

    def test_monthly_web_only_uses_enabled_areas_and_resets_windows_output(self):
        config = self.root / 'config/auditorias.json'
        config.parent.mkdir()
        config.write_text(json.dumps({'areas': ['linux', 'firewalls']}))
        identifier = str(uuid4())
        with patch('services.access_review_v1.run_automate.execute', return_value=0):
            self.assertEqual(execute_inside_pad(identifier, root=self.root, windows_output='xlsx'), 0)
        job = self.store.get(identifier)
        self.assertEqual(job['meta']['audits'], ['linux', 'firewalls'])
        self.assertEqual(job['meta']['windows_output'], 'ambos')

    def test_documents_have_manual_and_annual_paths_and_downloads_still_work(self):
        manual,monthly=self.job(ended=self.now),self.job('monthly',ended=self.now)
        manual_dir=self.publish(manual)
        monthly_dir=self.publish(monthly)
        self.assertEqual(manual_dir,self.root/'runtime/r'/manual['id'])
        self.assertEqual(monthly_dir,self.root/'runtime/r'/monthly['id'])
        self.assertTrue((self.root/'dados/documentos/2026/Dez/Servidores Windows/Windows_RevisaoMensal_20261210.docx').is_file())
        self.assertTrue((self.root/'dados/documentos/RevisoesManuais'/f'{manual["id"]}_20261210_1158.zip').is_file())
        self.assertFalse(any(path.is_dir() for path in (self.root/'dados/documentos/RevisoesManuais').iterdir()))
        self.assertEqual(len(list_document_executions(self.root)),2)
        with build_documents_zip(self.root,execution_id=manual['id']) as bundle:
            self.assertGreater(len(bundle.read()),0)
        with build_documents_zip(self.root,execution_id=monthly['id']) as bundle:
            self.assertGreater(len(bundle.read()),0)

    def test_collection_config_and_outputs_are_isolated_without_copying_credentials(self):
        config=self.root/'config/auditorias.json'
        config.parent.mkdir()
        config.write_text('{}')
        secret=self.root/'.credentials/secret'
        secret.parent.mkdir()
        secret.write_text('SYNTHETIC_SECRET')
        home=collection_home(self.root,str(uuid4()),manual_attribution('pessoa'),self.now)
        self.assertTrue((home/'config/auditorias.json').is_file())
        self.assertEqual(home.parent,self.root/'runtime/c')
        self.assertNotIn('documentos',home.parts)
        self.assertFalse((home/'.credentials').exists())

    def test_manual_zip_is_flat_named_by_id_and_contains_system_names(self):
        from zipfile import ZipFile
        manual=self.job(ended=self.now)
        self.publish(manual)
        for area,folder,name in [('windows','ServidoresWindows','Usuarios-AD.xlsx'),
                                 ('linux','Linux','Revisao-linux-20261210-060000-000.docx')]:
            source=self.root/'dados/execucoes'/folder/name
            source.parent.mkdir(parents=True,exist_ok=True)
            source.write_bytes(area.encode())
            approve_documents(self.root,area,[source],manual['id'],attribution=manual['meta']['attribution'],created_at=manual['created_at'])
        archive=self.root/'dados/documentos/RevisoesManuais'/f'{manual["id"]}_20261210_1158.zip'
        with ZipFile(archive) as bundle:
            self.assertEqual(set(bundle.namelist()),{'Windows.docx','Windows.xlsx','Linux.docx'})
            self.assertEqual(bundle.read('Windows.xlsx'),b'windows')
        with build_documents_zip(self.root,execution_id=manual['id'],audit_ids=['linux']) as stream,ZipFile(stream) as bundle:
            self.assertEqual(bundle.namelist(),['Linux.docx'])
            self.assertEqual(stream.review_download_name,archive.name)
        self.assertEqual(list((self.root/'dados/documentos/RevisoesManuais').iterdir()),[archive])

    def test_monthly_same_day_conflict_preserves_different_contents(self):
        from services.access_review_v1.documents import published_document
        first,second=self.job('monthly',ended=self.now),self.job('monthly',ended=self.now)
        source=self.publish(first)
        document=self.root/'dados/execucoes/ServidoresWindows/Revisao-Acessos-AD.docx'
        document.write_bytes(b'new monthly revision')
        approve_documents(self.root,'windows',[document],second['id'],attribution=monthly_attribution(),created_at=second['created_at'])
        self.assertEqual(published_document(self.root,first['id'],'windows',document.name).read_bytes(),b'documento de teste')
        self.assertEqual(published_document(self.root,second['id'],'windows',document.name).read_bytes(),b'new monthly revision')

    def test_manual_cleanup_removes_flat_zip_and_short_workspaces(self):
        from services.access_review_v1.collector_diagnostics import save_diagnostic
        old=self.job(ended=self.now-46*86400)
        self.store.save(old)
        self.publish(old)
        home=collection_home(self.root,old['id'],old['meta']['attribution'],old['created_at'])
        archive=next((self.root/'dados/documentos/RevisoesManuais').glob('*.zip'))
        diagnostic=self.root/'runtime'/save_diagnostic(self.root,old['id'],'linux',1,{'code':'COLLECTION_FAILED'})
        report=run(self.root,now=self.now,force=True)
        self.assertEqual(report['errors'],[])
        self.assertIn(old['id'],report['removed'])
        self.assertFalse(archive.exists())
        self.assertFalse(home.exists())
        self.assertFalse(diagnostic.exists())

    def test_cleanup_can_remove_exact_id_zip_without_manifest(self):
        old=self.job(ended=self.now-46*86400)
        self.store.save(old)
        folder=self.root/'dados/documentos/RevisoesManuais'
        folder.mkdir(parents=True)
        orphan=folder/f'{old["id"]}_20261210_1158.zip'
        orphan.write_bytes(b'orphan archive')
        other=folder/f'{uuid4()}_20261210_1158.zip'
        other.write_bytes(b'other archive')
        self.assertIn(old['id'],run(self.root,now=self.now,force=True)['removed'])
        self.assertFalse(orphan.exists())
        self.assertTrue(other.exists())

    def test_legacy_manual_workspace_moves_out_of_documents_and_zip_remains_downloadable(self):
        from zipfile import ZipFile
        manual=self.job(ended=self.now)
        legacy=self.root/'dados/documentos/RevisoesManuais'/manual['id']
        document=legacy/'ServidoresWindows/Revisao-Acessos-AD.docx'
        document.parent.mkdir(parents=True)
        document.write_bytes(b'legacy')
        stat=document.stat()
        (legacy/'manifest.json').write_text(json.dumps({'id':manual['id'],
            'created_at':datetime.fromtimestamp(manual['created_at'],timezone.utc).isoformat(),
            'attribution':manual['meta']['attribution'],'documents':{'ServidoresWindows/'+document.name:{
                'area':'windows','size':stat.st_size,'mtime_ns':stat.st_mtime_ns}}}))
        workspace=legacy/'_coleta'
        workspace.mkdir()
        (workspace/'original.txt').write_bytes(b'raw-collection')
        manual['meta']['collection_home']=workspace.relative_to(self.root).as_posix()
        self.store.save(manual)
        report=run(self.root,now=self.now,force=True)
        self.assertEqual(report['errors'],[])
        self.assertFalse(legacy.exists())
        updated=self.store.get(manual['id'])['meta']['collection_home']
        self.assertEqual((self.root/updated/'original.txt').read_bytes(),b'raw-collection')
        with build_documents_zip(self.root,execution_id=manual['id']) as stream,ZipFile(stream) as archive:
            self.assertEqual(archive.read('Windows.docx'),b'legacy')

    def test_workspace_remains_readable_when_sql_pointer_save_is_uncertain(self):
        from services.access_review_history_repository import AccessReviewHistoryError
        for committed in (False, True):
            with self.subTest(committed=committed):
                manual = self.job(ended=self.now)
                legacy = self.root/'dados/documentos/RevisoesManuais'/manual['id']
                workspace = legacy/'_coleta'
                workspace.mkdir(parents=True)
                (workspace/'original.txt').write_bytes(b'raw-collection')
                (legacy/'manifest.json').write_text(json.dumps({'id':manual['id'],
                    'created_at':datetime.fromtimestamp(manual['created_at'],timezone.utc).isoformat(),
                    'attribution':manual['meta']['attribution'],'documents':{}}))
                manual['meta']['collection_home'] = workspace.relative_to(self.root).as_posix()
                self.store.save(manual)
                save = JobStore.save
                def fail(store, value):
                    if committed:
                        save(store, value)
                    raise AccessReviewHistoryError()
                with patch.object(JobStore, 'save', fail):
                    report = run(self.root,now=self.now,force=True)
                self.assertTrue(any(error['id']==manual['id'] for error in report['errors']))
                selected = self.store.get(manual['id'])['meta']['collection_home']
                self.assertEqual((self.root/selected/'original.txt').read_bytes(), b'raw-collection')
                self.assertEqual((workspace/'original.txt').read_bytes(), b'raw-collection')

    def test_45_day_cleanup_removes_manual_artifacts_and_keeps_monthly_and_recent(self):
        old=self.job(ended=self.now-46*86400)
        recent=self.job(ended=self.now-44*86400)
        monthly=self.job('monthly',ended=self.now-1000*86400)
        paths={}
        for job in (old,recent,monthly):
            self.store.save(job)
            paths[job['id']]=self.publish(job)
        recovery=self.root/'dados/recuperacao'/old['id']
        recovery.mkdir(parents=True)
        (recovery/'capture.png').write_bytes(b'png')
        log=self.root/'runtime'/('automate-'+old['id']+'.log')
        log.parent.mkdir(exist_ok=True)
        log.write_text('log')
        report=run(self.root,now=self.now,force=True)
        self.assertEqual(report['removed'],[old['id']])
        self.assertFalse(paths[old['id']].exists())
        self.assertFalse(recovery.exists())
        self.assertFalse(log.exists())
        self.assertIsNone(self.store.get(old['id']))
        self.assertTrue(paths[recent['id']].exists())
        self.assertTrue(paths[monthly['id']].exists())
        self.assertIsNotNone(self.store.get(monthly['id']))

    def test_active_review_prevents_cleanup_even_when_old(self):
        active=self.job()
        active['created_at']=self.now-60*86400
        self.store.save(active)
        directory=self.publish(active)
        self.assertEqual(run(self.root,now=self.now,force=True)['code'],'REVIEW_BUSY')
        self.assertTrue(directory.exists())

    def test_legacy_monthly_migrates_to_year_without_expiring_and_unknown_is_preserved(self):
        monthly=self.job('monthly',ended=self.now-500*86400)
        self.store.save(monthly)
        for job in (monthly,self.job(ended=self.now)):
            path=self.root/'dados/documentos'/job['id']
            path.mkdir(parents=True)
            (path/'manifest.json').write_text(json.dumps({'id':job['id'],'created_at':datetime.fromtimestamp(self.now,timezone.utc).isoformat(),'documents':{}}))
        report=run(self.root,now=self.now,force=True)
        self.assertIn(monthly['id'],report['migrated'])
        self.assertTrue((self.root/'runtime/r'/monthly['id']/'manifest.json').is_file())
        self.assertEqual(len(list((self.root/'dados/documentos').glob('*/manifest.json'))),1)

    def test_monthly_month_system_layout_preserves_multiple_areas_and_runs(self):
        first,second=self.job('monthly',ended=self.now),self.job('monthly',ended=self.now)
        self.publish(first)
        self.publish(second)
        linux=self.root/'dados/execucoes/Linux/Revisao-linux-20261210-060000-000.docx'
        linux.parent.mkdir(parents=True)
        linux.write_bytes(b'linux')
        approve_documents(self.root,'linux',[linux],first['id'],attribution=monthly_attribution(),created_at=first['created_at'])
        month=self.root/'dados/documentos/2026/Dez'
        self.assertTrue((month/'Servidores Windows/Windows_RevisaoMensal_20261210.docx').is_file())
        self.assertTrue((month/'Servidores Windows'/('Windows_RevisaoMensal_20261210_'+second['id'].replace('-','')+'.docx')).is_file())
        self.assertTrue((month/'Linux/Linux_RevisaoMensal_20261210.docx').is_file())
        self.assertFalse(any(path.is_dir() for path in (month/'Servidores Windows').iterdir()))
        self.assertEqual(len(list_document_executions(self.root)),2)
        with build_documents_zip(self.root,execution_id=first['id']) as bundle:
            from zipfile import ZipFile
            with ZipFile(bundle) as archive:
                self.assertEqual(len(archive.namelist()),2)

    def test_year_only_monthly_archive_migrates_with_download_intact(self):
        monthly=self.job('monthly',ended=self.now)
        self.store.save(monthly)
        legacy=self.root/'dados/documentos/2026'/monthly['id']
        document=legacy/'ServidoresWindows/Revisao-Acessos-AD.docx'
        document.parent.mkdir(parents=True)
        document.write_bytes(b'arquivo anterior')
        stat=document.stat()
        (legacy/'manifest.json').write_text(json.dumps({'id':monthly['id'],
            'created_at':datetime.fromtimestamp(self.now,timezone.utc).isoformat(),
            'attribution':monthly_attribution(), 'documents':{'ServidoresWindows/'+document.name:{
                'area':'windows','size':stat.st_size,'mtime_ns':stat.st_mtime_ns}}}))
        report=run(self.root,now=self.now,force=True)
        self.assertEqual(report['errors'],[])
        target=self.root/'dados/documentos/2026/Dez/Servidores Windows/Windows_RevisaoMensal_20261210.docx'
        self.assertEqual(target.read_bytes(),b'arquivo anterior')
        with build_documents_zip(self.root,execution_id=monthly['id']) as bundle:
            self.assertGreater(len(bundle.read()),0)

    def test_month_name_uses_brasilia_even_when_utc_year_has_changed(self):
        monthly=self.job('monthly',ended=self.now)
        monthly['created_at']=datetime(2027,1,1,1,tzinfo=timezone.utc).timestamp()
        directory=self.publish(monthly)
        self.assertEqual(directory,self.root/'runtime/r'/monthly['id'])
        self.assertTrue((self.root/'dados/documentos/2026/Dez/Servidores Windows/Windows_RevisaoMensal_20261231.docx').is_file())

    def test_interrupted_monthly_migration_keeps_downloads_available_and_can_resume(self):
        import shutil
        from zipfile import ZipFile
        monthly=self.job('monthly',ended=self.now)
        self.store.save(monthly)
        directory=self.root/'dados/documentos/2026'/monthly['id']
        records={}
        for area,folder,name in [('windows','ServidoresWindows','Revisao-Acessos-AD.docx'),
                                 ('linux','Linux','Revisao-linux-20261210-060000-000.docx')]:
            source=directory/folder/name
            source.parent.mkdir(parents=True,exist_ok=True)
            source.write_bytes(area.encode())
            stat=source.stat()
            records[folder+'/'+name]={'area':area,'size':stat.st_size,'mtime_ns':stat.st_mtime_ns}
        (directory/'manifest.json').write_text(json.dumps({'id':monthly['id'],
            'created_at':datetime.fromtimestamp(self.now,timezone.utc).isoformat(),
            'attribution':monthly_attribution(),'documents':records}))
        copy=shutil.copy2
        def interrupted(source,destination,*args,**kwargs):
            if str(source).endswith('Revisao-linux-20261210-060000-000.docx'):
                raise PermissionError('Falha de teste')
            return copy(source,destination,*args,**kwargs)
        with patch('services.access_review_v1.storage.shutil.copy2',side_effect=interrupted):
            report=run(self.root,now=self.now,force=True)
        self.assertTrue(report['errors'])
        with build_documents_zip(self.root,execution_id=monthly['id']) as bundle, ZipFile(bundle) as archive:
            self.assertEqual(len(archive.namelist()),2)

        self.assertEqual(run(self.root,now=self.now+86400,force=True)['errors'],[])
        with build_documents_zip(self.root,execution_id=monthly['id']) as bundle, ZipFile(bundle) as archive:
            self.assertEqual(len(archive.namelist()),2)

    def test_manifest_checkpoint_failure_never_removes_the_only_downloadable_copy(self):
        from zipfile import ZipFile
        from services.access_review_v1 import storage
        monthly = self.job('monthly', ended=self.now)
        self.store.save(monthly)
        directory = self.root / 'dados/documentos/2026' / monthly['id']
        document = directory / 'ServidoresWindows/Revisao-Acessos-AD.docx'
        document.parent.mkdir(parents=True)
        document.write_bytes(b'original evidence before checkpoint')
        info = document.stat()
        record = {'id': monthly['id'], 'created_at': datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
                  'attribution': monthly_attribution(), 'documents': {'ServidoresWindows/' + document.name:
                      {'area': 'windows', 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}}}
        (directory / 'manifest.json').write_text(json.dumps(record), encoding='utf-8')
        write = storage.write_manifest

        def fail_checkpoint(root, target, value):
            if Path(target) == directory and any(row.get('path') for row in value['documents'].values()):
                raise PermissionError('Synthetic manifest checkpoint failure')
            return write(root, target, value)

        with patch.object(storage, 'write_manifest', side_effect=fail_checkpoint):
            report = run(self.root, now=self.now, force=True)
        self.assertTrue(report['errors'])
        with build_documents_zip(self.root, execution_id=monthly['id']) as bundle, ZipFile(bundle) as archive:
            self.assertEqual(archive.read(archive.namelist()[0]), b'original evidence before checkpoint')
        self.assertEqual(run(self.root, now=self.now+86400, force=True)['errors'], [])

    def test_symlink_outside_root_is_not_followed_or_deleted(self):
        old=self.job(ended=self.now-50*86400)
        self.store.save(old)
        directory=self.publish(old)
        outside=Path(self.temp.name).parent/('sentinel-safe-'+str(uuid4()))
        outside.mkdir()
        self.addCleanup(lambda:outside.rmdir())
        try:
            (directory/'escape').symlink_to(outside,target_is_directory=True)
        except OSError:
            self.skipTest('Criação de symlink não permitida neste Windows.')
        report=run(self.root,now=self.now,force=True)
        self.assertNotIn(old['id'],report['removed'])
        self.assertTrue(directory.exists())
        self.assertTrue(outside.exists())

    def test_delete_rejects_parent_or_instance_root_before_any_recursive_operation(self):
        from services.access_review_v1.maintenance import _delete_tree
        for target in (self.root,self.root.parent):
            with self.assertRaises(ValueError):
                _delete_tree(self.root,target)
        self.assertTrue(self.root.is_dir())

    def test_manual_audit_expires_with_files_and_monthly_history_ignores_age_and_count(self):
        from services.access_review_v1.notifications import store_audit_execution
        def payload(job):
            date=datetime.fromtimestamp(job['meta']['execution_finished_at'],timezone.utc).isoformat()
            return {'execucao_id':job['id'],'origem':'automacao-auditoria','status':'SUCESSO','titulo':'Revisão','mensagem':'Resumo',
                    'severidade':'informacao','data':date,'resumo':{'executado_em':date,
                    'somente_montagem':False,'navegador_compartilhado':False,'documentos_validos':True,
                    'prints_removidos':0,'attribution':job['meta']['attribution'],
                    'auditorias':[{'id':'windows','nome':'Windows','status':'OK','tentativas':1,'inicio':date,'fim':date}]}}
        jobs=[self.job('monthly',ended=self.now-1000*86400), self.job('monthly',ended=self.now-500*86400),
              self.job(ended=self.now-46*86400),self.job(ended=self.now-44*86400)]
        audit=self.root/'executions.sqlite3'
        for job in jobs:
            self.store.save(job)
            self.publish(job)
            store_audit_execution(payload(job),path=audit,now=datetime.fromtimestamp(self.now+1000*86400,timezone.utc))
        with closing(sqlite3.connect(audit)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM audit_execution').fetchone()[0],4)
        run(self.root,now=self.now,force=True)
        with closing(sqlite3.connect(audit)) as db:
            remaining={row[0] for row in db.execute('SELECT execution_id FROM audit_execution')}
        self.assertEqual(remaining,{jobs[0]['id'],jobs[1]['id'],jobs[3]['id']})

    def test_cleaner_cannot_race_a_new_admission(self):
        from filelock import FileLock
        lock=self.root/'runtime/admission.lock'
        lock.parent.mkdir()
        with FileLock(str(lock)):
            with self.assertRaises(ReviewBusyError) as denied:
                self.store.claim(self.job())
        self.assertEqual(denied.exception.code,'REVIEW_MAINTENANCE_BUSY')


if __name__=='__main__':
    unittest.main()
