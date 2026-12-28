"""V2 schema validation and bounded streaming transport; no live activation."""
from contextlib import contextmanager
from itertools import zip_longest
from pathlib import Path
import re
import sqlite3
from time import monotonic

from services.alertad_v2_schema import STORES
from scripts.database.audit_alertad_source import local_file

DATABASE=re.compile(r'sentinel_alertad_v2_model_[0-9]{8}_[0-9]{6}_[0-9]{3}')
MAX_CELL=4*1024**2
MAX_ROW=8*1024**2


class ModelError(ValueError):
    def __init__(self,code='modelo_v2_nao_confirmado'):
        self.code=code
        super().__init__(code)


def require(condition,code='modelo_v2_nao_confirmado'):
    if not condition: raise ModelError(code)


def target(kind,table):
    require(kind in STORES and table in STORES[kind]['tables'])
    return 'operacional.alertad_v2_'+kind+'_'+table


def schema(db,kind):
    require(kind in STORES)
    spec=STORES[kind]
    require(db.execute('PRAGMA application_id').fetchone()==(spec['application_id'],),'identidade_banco_divergente')
    require(db.execute('PRAGMA user_version').fetchone()==(spec['version'],),'versao_nao_suportada')
    require(db.execute('PRAGMA journal_mode').fetchone()==('delete',),'modo_journal_divergente')
    actual={name:sql for name,sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name<>'sqlite_sequence'")}
    require(set(actual)==set(spec['tables']),'tabelas_divergentes')
    require(db.execute("SELECT name FROM sqlite_master WHERE type IN ('view','trigger') LIMIT 1").fetchone() is None,'views_triggers_nao_previstos')
    sequence=db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'").fetchone()
    require((sequence is not None)==(kind=='capture'),'sequencia_nao_prevista')
    indexes={name:' '.join(sql.split()) for name,sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")}
    expected_indexes={name:' '.join(sql.split()) for table in spec['tables'].values() for name,sql in table['indexes']}
    require(indexes==expected_indexes,'indices_divergentes')
    for table,expected in spec['tables'].items():
        require(' '.join(actual[table].split())==' '.join(expected['sql'].split()),'ddl_tabela_divergente')
        columns=tuple((row[1],row[2],bool(row[3]),row[4],row[5]) for row in db.execute('PRAGMA table_info("'+table+'")'))
        require(columns==expected['columns'],'colunas_divergentes')
        fks=tuple(tuple(row) for row in db.execute('PRAGMA foreign_key_list("'+table+'")'))
        require(fks==expected['foreign_keys'],'foreign_keys_divergentes')
    return spec


def authorizer(kind,*,metadata_only):
    tables=STORES[kind]['tables']
    def check(action,first,second,database,trigger):
        if action in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_TRANSACTION): return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_PRAGMA and (
            first in ('application_id','user_version','journal_mode','query_only') and second is None or
            first in ('table_info','foreign_key_list') and second in tables): return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_READ:
            if first=='sqlite_master' and second in ('name','sql','type'): return sqlite3.SQLITE_OK
            if first=='sqlite_sequence' and second in ('name','seq'): return sqlite3.SQLITE_OK
            if first=='queue_counters' and second in ('lane','pending'): return sqlite3.SQLITE_OK
            if not metadata_only and first in tables and (second in {c[0] for c in tables[first]['columns']} or
                (second or '').lower() in ('rowid','')): return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    return check


@contextmanager
def source(path,kind,*,metadata_only=False,seconds=3600):
    path=Path(path)
    require(local_file(path))
    for suffix in ('-wal','-shm','-journal'): local_file(Path(str(path)+suffix))
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=0.25,isolation_level=None)
    try:
        db.enable_load_extension(False)
        db.execute('PRAGMA query_only=ON'); db.execute('PRAGMA trusted_schema=OFF')
        until=monotonic()+seconds
        db.set_progress_handler(lambda:int(monotonic()>until),1000)
        db.set_authorizer(authorizer(kind,metadata_only=metadata_only))
        db.execute('BEGIN')
        schema(db,kind)
        yield db
    finally:
        db.close()


def highwater(db,kind):
    if kind!='capture': return 0
    rows=db.execute('SELECT name,seq FROM sqlite_sequence').fetchall()
    require(not rows or len(rows)==1 and rows[0][0]=='capture_events' and type(rows[0][1]) is int and 0<=rows[0][1]<2**63)
    return rows[0][1] if rows else 0


def fields(table): return ['source_order']+[column[0] for column in table['columns']]
def quoted(names): return ','.join('"'+name+'"' for name in names)


def rows(db,table,contract):
    # Iteration steps one local SQLite row at a time. No fetchall/fetchmany over
    # payload tables, and no multi-million-row Python list or JSON bundle.
    cursor=db.execute('SELECT rowid,'+quoted(c[0] for c in contract['columns'])+' FROM "'+table+'" ORDER BY rowid')
    try:
        previous=None
        for row in cursor:
            require(type(row[0]) is int and -(2**63)<=row[0]<2**63 and (previous is None or row[0]>previous))
            previous=row[0]
            size=0
            for value,(_,kind,nonnull,default,pk) in zip(row[1:],contract['columns']):
                if value is None: require(not nonnull)
                elif kind=='INTEGER': require(type(value) is int and -(2**63)<=value<2**63)
                else:
                    require(kind=='TEXT' and type(value) is str and '\x00' not in value)
                    length=len(value.encode('utf-8')); require(length<=MAX_CELL); size+=length
            require(size<=MAX_ROW)
            yield tuple(row)
    finally: cursor.close()


def empty(cursor):
    for name in ('operacional.alertad_v2_source_control','operacional.alertad_v2_table_control'):
        cursor.execute('SELECT count(*) FROM '+name); require(cursor.fetchone()==(0,))
    for kind,spec in STORES.items():
        for name in spec['tables']:
            cursor.execute('SELECT count(*) FROM '+target(kind,name)); require(cursor.fetchone()==(0,))


def transfer(cursor,sources):
    require(set(sources)==set(STORES))
    cursor.execute('SELECT current_database(),current_user,inet_server_port()')
    identity=cursor.fetchone()
    require(identity is not None and DATABASE.fullmatch(identity[0]) is not None and identity[1:]==('sentinel_collector',5433))
    empty(cursor)
    report={}
    for kind,spec in STORES.items():
        db=sources[kind]
        require(db.in_transaction and db.execute('PRAGMA query_only').fetchone()==(1,))
        schema(db,kind)
        seq=highwater(db,kind)
        cursor.execute('INSERT INTO operacional.alertad_v2_source_control VALUES (%s,%s,%s,%s)',
            (kind,spec['application_id'],spec['version'],seq))
        totals={}
        for name,table in spec['tables'].items():
            field_list=quoted(fields(table))
            count,last=0,0
            with cursor.copy('COPY '+target(kind,name)+' ('+field_list+') FROM STDIN') as writer:
                for row in rows(db,name,table):
                    writer.write_row(row); count+=1; last=row[0]
            # COPY TO + explicit codecs compares every value without buffering the
            # destination result set in memory or relying on a digest alone.
            with cursor.copy('COPY (SELECT '+field_list+' FROM '+target(kind,name)+' ORDER BY source_order) TO STDOUT') as reader:
                reader.set_types(['int8']+['int8' if c[1]=='INTEGER' else 'text' for c in table['columns']])
                sentinel=object()
                for original,returned in zip_longest(rows(db,name,table),reader.rows(),fillvalue=sentinel):
                    require(original is not sentinel and returned is not sentinel and original==returned)
            cursor.execute('INSERT INTO operacional.alertad_v2_table_control VALUES (%s,%s,%s)',(kind,name,last))
            totals[name]=count
        report[kind]=totals
    return {'registros_por_banco_e_tabela':report,'comparacao_integral_por_streaming':True,
            'ordem_rowid_e_nulls_preservados':True,'contadores_autoincrement_preservados':True,
            'json_datas_e_tokens_nao_reinterpretados':True}
