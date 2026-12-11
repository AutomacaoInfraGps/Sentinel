"""Orquestracao offline da correlacao: leitura, reconciliacao e exportacao."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from scripts.analyze_alertad_correlation import analyze, read_capture, save_report


class CorrelationAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.records=[dict(event_key=key,event_id=event_id,account='conta.001',ip='ip.001',
            workstation='host.001',source_host='host.002',authentication_package='NTLM',
            occurred_at_utc='2026-11-26T15:00:00+00:00',logon_type='3',outcome='failure',status='0xc000006a')
            for key,event_id in [('a',4625),('b',4776)]]
        self.capture=self.root/'capture.zip'
        with ZipFile(self.capture,'x') as archive:
            archive.writestr('metadata.json',json.dumps(dict(format='alertad-correlation-capture-v1')))
            archive.writestr('events.jsonl','\n'.join(json.dumps(row) for row in self.records))

    def test_all_windows_reconcile_with_preserved_source_and_traceable_pairs(self):
        before=hashlib.sha256(self.capture.read_bytes()).hexdigest()
        report=analyze(read_capture(self.capture))
        for result in report['results']:
            self.assertEqual(2,result['distinct_failure_events'])
            self.assertEqual(1,result['estimated_failure_attempts'])
            self.assertEqual(1,result['paired_groups'])
            self.assertEqual(2*result['paired_groups']+result['unpaired_events'],result['distinct_failure_events'])
        self.assertEqual(before,hashlib.sha256(self.capture.read_bytes()).hexdigest())

    def test_report_is_experimental_and_never_overwrites(self):
        report=analyze(self.records)
        save_report(report,self.root/'out')
        saved=json.loads((self.root/'out/correlation.json').read_text(encoding='utf-8'))
        self.assertTrue(saved['results'][0]['experimental'])
        self.assertFalse(saved['results'][0]['guaranteed_unique_logins'])
        with self.assertRaises(FileExistsError):
            save_report(report,self.root/'out')

    def test_cli_runs_without_worker_and_records_capture_hash(self):
        script=Path(__file__).resolve().parents[2]/'scripts/analyze_alertad_correlation.py'
        result=subprocess.run([sys.executable,'-B',str(script),'--capture',str(self.capture),
            '--output',str(self.root/'cli')],capture_output=True,text=True,timeout=30)
        self.assertEqual(0,result.returncode,result.stderr)
        data=json.loads((self.root/'cli/correlation.json').read_text(encoding='utf-8'))
        self.assertEqual(hashlib.sha256(self.capture.read_bytes()).hexdigest(),data['source']['sha256'])

    def test_wrong_capture_format_is_rejected(self):
        other=self.root/'other.zip'
        with ZipFile(other,'x') as archive:
            archive.writestr('metadata.json','{}')
        with self.assertRaises(ValueError):
            read_capture(other)
