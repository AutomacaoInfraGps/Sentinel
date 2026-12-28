"""Transport/check primitives. No automatic activation, retry, task or file changes."""
import hashlib
import json
from scripts.database import rehearse_alertad_v1 as model
from services.alertad_v1_schema import COLUMNS
from services.alertad_v1_storage import origin


def digest(bundle):
    model.validate(bundle)
    return hashlib.sha256(json.dumps(bundle, sort_keys=True, ensure_ascii=True,
                                    allow_nan=False).encode()).hexdigest()


def next_order(bundle):
    model.validate(bundle)
    result = max(0,max((row[0] for rows in bundle['tables'].values() for row in rows),default=0)) + 1
    model.require(1 <= result < 2**63)
    return result


def checked(cursor, bundle, source):
    model.validate(bundle)
    for table, columns in COLUMNS.items():
        fields = ','.join('"'+name+'"' for name in ['source_order']+[c[0] for c in columns])
        cursor.execute('SELECT '+fields+' FROM operacional.alertad_v1_'+table+' ORDER BY source_order')
        model.require(cursor.fetchall() == [tuple(row) for row in bundle['tables'][table]])
    cursor.execute('SELECT source_schema,occurrence_highwater,next_source_order FROM operacional.alertad_v1_state WHERE id=1')
    model.require(cursor.fetchone() == (7,bundle['occurrence_highwater'],next_order(bundle)))
    cursor.execute('SELECT source_path,source_digest FROM operacional.alertad_v1_cutover WHERE id=1')
    model.require(cursor.fetchone() == (origin(source),digest(bundle)))


def load(cursor, bundle, source):
    model.validate(bundle)
    model.require([row[2] for row in bundle['tables']['runtime_metadata'] if row[1]=='database_mode'] == ['production'])
    # Both source and every destination table must be validated before any insert.
    source = origin(source)
    from services.alertad_v1_sql_worker import LOCK_NAMESPACE, LOCK_RESOURCE
    cursor.execute('SELECT pg_try_advisory_xact_lock(%s::integer,%s::integer)',(LOCK_NAMESPACE,LOCK_RESOURCE))
    model.require(cursor.fetchone() == (True,))
    model.model_empty(cursor)
    cursor.execute('SELECT count(*) FROM operacional.alertad_v1_cutover')
    model.require(cursor.fetchone() == (0,))
    cursor.execute('SELECT epoch,owner_pid FROM operacional.alertad_v1_worker_fence WHERE id=1')
    model.require(cursor.fetchone() == (0,None))
    for table in model.TABLE_ORDER:
        names = ['source_order']+[column[0] for column in COLUMNS[table]]
        fields = ','.join('"'+name+'"' for name in names)
        statement = ('INSERT INTO operacional.alertad_v1_'+table+' ('+fields+') VALUES ('+
                     ','.join('%s' for _ in names)+') RETURNING '+fields)
        for row in bundle['tables'][table]:
            cursor.execute(statement,row)
            model.require(cursor.fetchone() == tuple(row))
    cursor.execute('INSERT INTO operacional.alertad_v1_state '
        '(id,source_schema,occurrence_highwater,next_source_order) VALUES (1,7,%s,%s)',
        (bundle['occurrence_highwater'],next_order(bundle)))
    cursor.execute('INSERT INTO operacional.alertad_v1_cutover VALUES (1,%s,%s)',(source,digest(bundle)))
    checked(cursor,bundle,source)
