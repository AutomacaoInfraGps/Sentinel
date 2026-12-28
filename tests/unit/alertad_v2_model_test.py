from contextlib import closing
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest

from scripts.database import alertad_v2_model as model, rehearse_alertad_v2_model as rehearsal
from scripts.database import audit_alertad_v2_model as audit
from services.alertad_v2_schema import STORES
from tools.manual import build_alertad_v2_model as build

DATABASE='sentinel_alertad_v2_model_20261228_120000_001'


class Copy:
    def __init__(self,db,sql): self.db,self.sql,self.types=db,sql,None
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def write_row(self,row):
        match=re.fullmatch(r'COPY (\S+) \((.*?)\) FROM STDIN',self.sql)
        self.db.raw.execute('INSERT INTO '+match[1].replace('operacional.','')+' ('+match[2]+') VALUES ('+','.join('?' for _ in row)+')',row)
    def set_types(self,values): self.types=values
    def rows(self):
        self.db.copy_reads+=1
        query=self.sql.removeprefix('COPY (').removesuffix(') TO STDOUT').replace('operacional.','')
        for row in self.db.raw.execute(query):
            if self.db.corrupt and self.db.copy_reads==1: yield (row[0]+1,*row[1:])
            else: yield row


class Cursor:
    def __init__(self,db): self.db=db; self.fake=None; self.cursor=None
    def __enter__(self): return self
    def __exit__(self,*args):
        if self.cursor is not None: self.cursor.close()
    def execute(self,sql,params=()):
        self.fake=None
        if sql.startswith('SET '): return
        if sql.startswith('SELECT current_database()'):
            self.fake=[(self.db.database,'sentinel_collector',5433)]; return
        if not self.db.raw.in_transaction: self.db.raw.execute('BEGIN')
        self.cursor=self.db.raw.execute(sql.replace('operacional.','').replace('%s','?'),params)
    def fetchone(self): return self.fake.pop(0) if self.fake is not None else self.cursor.fetchone()
    def copy(self,sql): return Copy(self.db,sql)


class Connection:
    autocommit=False
    def __init__(self,path,*,corrupt=False,database=DATABASE):
        self.raw=sqlite3.connect(path,isolation_level=None)
        self.raw.create_collation('C',lambda a,b:(a>b)-(a<b))
        self.raw.execute('PRAGMA foreign_keys=ON')
        self.database,self.corrupt,self.copy_reads,self.closed=database,corrupt,0,False
    def cursor(self): return Cursor(self)
    def rollback(self): self.raw.rollback()
    def close(self): self.closed=True; self.raw.close()


class V2ModelTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name); self.dest=self.root/'destination.db'
        ddl=build.DDL.read_text(encoding='utf-8')
        with closing(sqlite3.connect(self.dest)) as db:
            db.create_collation('C',lambda a,b:(a>b)-(a<b))
            for name,body in re.findall(r'CREATE TABLE ([\w.]+)\s*\((.*?)\);',ddl,re.S):
                db.execute('CREATE TABLE '+name.replace('operacional.','')+' ('+body.replace('operacional.','')+')')
            db.commit()
    def test_generated_contract_and_ddl_match_current_store_schemas(self):
        contract=build.fixture_contract()
        self.assertEqual(contract,STORES)
        self.assertEqual(build.ddl(contract),build.DDL.read_text(encoding='utf-8'))
        self.assertEqual(sum(len(s['tables']) for s in contract.values()),29)
        self.assertIn("current_database() !~ '^sentinel_alertad_v2_model_",build.ddl(contract))
    def test_copy_transport_compares_every_cell_and_rolls_back(self):
        connections=[]
        def factory():
            db=Connection(self.dest); connections.append(db); return db
        result=rehearsal.exercise(DATABASE,factory)
        self.assertTrue(result['rollback_confirmado'])
        self.assertEqual(result['registros_por_banco_e_tabela']['effects']['exceptions'],3)
        self.assertEqual(connections[0].copy_reads,29)
        self.assertTrue(connections[0].closed)
    def test_corrupted_destination_value_fails_full_comparison(self):
        with self.assertRaises(model.ModelError):
            rehearsal.exercise(DATABASE,lambda:Connection(self.dest,corrupt=True))
        with closing(sqlite3.connect(self.dest)) as db:
            db.create_collation('C',lambda a,b:(a>b)-(a<b))
            self.assertEqual(db.execute('SELECT count(*) FROM alertad_v2_source_control').fetchone(),(0,))
    def test_metadata_audit_never_queries_payload_tables(self):
        source=self.root/'source'; rehearsal.fixtures(source)
        report=audit.audit(source)
        self.assertTrue(report['auditoria_confirmada'])
        self.assertEqual(report['bancos']['capture']['highwater_autoincrement'],10000)
        self.assertFalse(report['tabelas_de_payloads_historicos_lidas'])
        with model.source(source/'capture.db','capture',metadata_only=True) as db:
            with self.assertRaises(sqlite3.DatabaseError): db.execute('SELECT payload_json FROM capture_events').fetchone()
            with self.assertRaises(sqlite3.DatabaseError): db.execute("DELETE FROM capture_events")
    def test_schema_drift_is_rejected_without_repairing_source(self):
        source=self.root/'source'; rehearsal.fixtures(source)
        with closing(sqlite3.connect(source/'effects.db')) as db:
            db.execute('CREATE TABLE unexpected(secret TEXT)'); db.commit()
        report=audit.audit(source)
        self.assertFalse(report['auditoria_confirmada'])
        self.assertFalse(report['bancos']['effects']['schema_confirmado'])
    def test_large_or_nul_values_are_not_silently_truncated(self):
        source=self.root/'source'; rehearsal.fixtures(source)
        with closing(sqlite3.connect(source/'effects.db')) as db:
            db.execute('UPDATE metadata SET value=?',('embedded\x00nul',)); db.commit()
        with model.source(source/'effects.db','effects') as db:
            with self.assertRaises(model.ModelError): list(model.rows(db,'metadata',STORES['effects']['tables']['metadata']))
    def test_deployment_comparison_does_not_export_commands_or_choose_ambiguous_profile(self):
        runner=str(audit.ROOT/'services/alertad_v2/scripts/run_hml.py')
        command='"C:\\private-python.exe" "'+runner+'" --profile integrated --scope "C:\\private-accounts.json"'
        result=audit.command_summary(command,Path(r'C:\AlertAD-Test\v2-integrated'))
        self.assertTrue(result['codigo_entrada_confere'])
        self.assertTrue(result['root_declarado_confere_com_configuracao_web'])
        self.assertNotIn('private',str(result))
        ambiguous=audit.command_summary(command+' --profile core',Path(r'C:\AlertAD-Test\v2-state'))
        self.assertEqual(ambiguous['perfil_declarado'],'nao_identificado')
        self.assertIsNone(ambiguous['root_declarado_confere_com_configuracao_web'])


if __name__=='__main__': unittest.main()
