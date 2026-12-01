"""Consulta de origens com banco sintetico; sem AD, rede ou mensagens."""
from contextlib import closing
import hashlib
import csv
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from services.alertad_v1.src.alertad.persistence import EventStore


class OriginsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = Path(__file__).resolve().parents[2]/'scripts/inspect_alertad_origins.ps1'
        code = self.script.read_text(encoding='utf-8').split("$collector = @'\n",1)[1].rsplit("\n'@",1)[0]
        self.namespace = {'__name__':'origins_test'}
        exec(compile(code,str(self.script),'exec'),self.namespace)
        self.store = EventStore(self.root/'test.db',database_mode='dry_run')
        self.sid = 'S-1-5-21-111111111-222222222-333333333-1101'
        self.store.sync_monitored_accounts([dict(SID=self.sid,SamAccountName='Fortinet')])
        self.index = 0

    def add(self, *, dc='dc1', ip='192.0.2.10', host=None, event=4771,
            at='2026-11-22T14:00:00+00:00', outcome='failure'):
        self.index += 1
        with closing(sqlite3.connect(self.store.database_path)) as c:
            c.execute('INSERT INTO authentication_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (str(self.index),self.sid,event,at,at,self.index,dc,outcome,'0x18',None,ip,host,None,None,0,'[]'))
            c.commit()

    def collect(self, mapping=''):
        return self.namespace['collect'](self.store.database_path,'fortinet','2026-11-22','2026-11-26',mapping)

    def test_daily_dc_region_and_event_counts_reconcile(self):
        mapping = self.root/'map.csv'
        mapping.write_text('Origem,Regional\n192.0.2.10,Regional A\nws-a,Regional A\n192.0.2.20,Regional B\n',encoding='utf-8')
        self.add()
        self.add(event=4776,ip=None,host='WS-A')
        self.add(event=4625,host='ws-a')
        self.add(dc='dc2',ip='192.0.2.20')
        self.add(at='2026-11-23T14:00:00+00:00')
        self.add(event=4776,outcome='success')
        result = self.collect(mapping)
        self.assertEqual(5,result['total_records'])
        day = result['days'][0]
        self.assertEqual(4,day['counts']['total'])
        region = day['dcs'][0]['origins'][0]
        self.assertEqual('Regional A',region['origin'])
        self.assertEqual({'4771':1,'4776':1,'4625':1,'total':3},region['counts'])
        self.assertEqual(3,len(region['addresses']))
        self.assertEqual(5,sum(dc['total'] for dc in result['dc_totals']))
        self.assertEqual(5,sum(origin['total'] for origin in result['origin_totals']))
        self.assertIsNone(result['days'][-1]['counts'])

    def test_brasilia_midnight_boundaries(self):
        for at in ('2026-11-22T02:59:59.999999+00:00','2026-11-22T03:00:00+00:00',
                   '2026-11-27T02:59:59.999999+00:00','2026-11-27T03:00:00+00:00'):
            self.add(at=at)
        result = self.collect()
        self.assertEqual(2,result['total_records'])
        self.assertEqual(1,result['days'][0]['counts']['4771'])
        self.assertEqual(1,result['days'][-1]['counts']['4771'])

    def test_unknown_origins_and_ip_normalization_do_not_use_dc_as_client(self):
        self.add(ip='::ffff:192.0.2.10')
        self.add(ip='192.0.2.10')
        self.add(ip=None)
        result = self.collect()
        self.assertEqual(2,len(result['origin_totals']))
        self.assertEqual('IP: 192.0.2.10',result['origin_totals'][0]['origin'])
        self.assertEqual('[Origem nao informada]',result['origin_totals'][1]['origin'])

    def test_mapping_conflict_is_explicit_and_not_counted_twice(self):
        mapping = self.root/'map.csv'
        mapping.write_text('Origem;Regional\n192.0.2.10;A\nws-a;B\n',encoding='utf-8')
        self.add(host='ws-a')
        result = self.collect(mapping)
        self.assertEqual(1,result['total_records'])
        self.assertIn('CONFLITO',result['origin_totals'][0]['origin'])

    def test_native_powershell_and_read_only_integrity(self):
        self.add()
        before = hashlib.sha256(self.store.database_path.read_bytes()).hexdigest()
        run = subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.script),
            '-Database',str(self.store.database_path),'-PythonPath',sys.executable,'-AsJson'],
            capture_output=True,text=True,timeout=30)
        self.assertEqual(0,run.returncode,run.stderr)
        self.assertEqual(1,json.loads(run.stdout)['total_records'])
        self.assertEqual(before,hashlib.sha256(self.store.database_path.read_bytes()).hexdigest())

    def test_preflight_names_missing_fields_without_printing_private_data(self):
        with closing(sqlite3.connect(self.store.database_path)) as c:
            c.execute('ALTER TABLE authentication_events RENAME COLUMN source_computer TO old_source')
            c.commit()
        with self.assertRaises(ValueError) as caught:
            self.collect()
        message = self.namespace['diagnosis'](caught.exception)
        self.assertIn('fase=sqlite_preflight',message)
        self.assertIn('missing_columns_source_computer',message)
        self.assertNotIn(str(self.root),message)

    def test_sqlite_lock_and_timeout_have_distinct_safe_diagnostics(self):
        for error, code in [('database is locked','database_locked'),('interrupted','query_timeout')]:
            result = self.namespace['diagnosis'](sqlite3.OperationalError(error))
            self.assertIn('codigo='+code,result)

    def test_excel_csv_views_reconcile_and_missing_day_stays_blank(self):
        self.add()
        self.add(event=4776,host='ws-a')
        self.add(at='2026-11-23T14:00:00+00:00',dc='dc2',event=4625)
        report = self.collect()
        destination = self.root/'excel'
        self.namespace['export_csv'](report,destination)
        for name in ['01_Resumo_DC_Origem.csv','02_Detalhamento_Diario.csv','03_IPs_Estacoes.csv']:
            self.assertTrue((destination/name).read_bytes().startswith(b'\xef\xbb\xbf'))
            with (destination/name).open(encoding='utf-8-sig',newline='') as stream:
                rows = list(csv.DictReader(stream,delimiter=';'))
            self.assertEqual(3,sum(int(row['Total de registros']) for row in rows))
        with (destination/'05_Cobertura.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows = list(csv.DictReader(stream,delimiter=';'))
        self.assertEqual('',rows[-1]['Registros selecionados'])
        self.assertEqual('Sem registros na base',rows[-1]['Disponibilidade'])
        self.assertTrue((destination/'LEIA-ME.txt').exists())
        with self.assertRaises(FileExistsError):
            self.namespace['export_csv'](report,destination)

    def test_event_text_cannot_become_an_excel_formula(self):
        self.add(ip=None,host='=HYPERLINK("https://example.invalid")')
        destination = self.root/'excel'
        self.namespace['export_csv'](self.collect(),destination)
        with (destination/'03_IPs_Estacoes.csv').open(encoding='utf-8-sig',newline='') as stream:
            row = next(csv.DictReader(stream,delimiter=';'))
        self.assertTrue(row['Estacao informada'].startswith("'="))

    def test_native_powershell_csv_export(self):
        self.add()
        destination = self.root/'csv-native'
        run = subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.script),
            '-Database',str(self.store.database_path),'-PythonPath',sys.executable,'-CsvDirectory',str(destination)],
            capture_output=True,text=True,timeout=30)
        self.assertEqual(0,run.returncode,run.stderr)
        self.assertEqual(5,len(list(destination.glob('*.csv'))))


if __name__ == '__main__':
    unittest.main()
