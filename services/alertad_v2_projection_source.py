"""One readonly PostgreSQL snapshot for the original V2 panel/detail renderer."""
from contextlib import contextmanager
import json

from services.alertad_v2_capture_sql import CaptureSQLError
from services.alertad_v2_effects_sql import Record, Result
from services.alertad_v2_projection_queries import QUERIES

# Aggregates return at most account x six months x supported alert kinds, not history.
ALERT_MONTHS = """SELECT account_id,kind,
    to_char(occurred_at::timestamptz AT TIME ZONE INTERVAL '-03:00','YYYY-MM') AS month,
    count(*) AS total FROM operacional.alertad_v2_effects_alerts
    JOIN operacional.alertad_v2_scope_accounts active ON active.account_sid=account_id
      AND active.revision=(SELECT revision FROM operacional.alertad_v2_scope_head WHERE singleton=1)
    WHERE occurred_at>=%s AND kind IN ('critical','preventive','after_lockout','locked')
    GROUP BY account_id,kind,month"""

EXPIRY_MONTHS = """WITH candidates AS (
    SELECT account,cycle,day FROM operacional.alertad_v2_directory_notices
    WHERE channel='teams' AND kind='password_expired' AND days>=7 AND day>=%s
    UNION
    SELECT item->>'account',item->>'cycle',n.day
    FROM operacional.alertad_v2_directory_notices n
    CROSS JOIN LATERAL json_array_elements(n.payload_json::json->'accounts') item
    WHERE n.channel='teams' AND n.kind='password_expired_summary' AND n.day>=%s
      AND CASE WHEN json_typeof(item->'expired_days')='number'
           AND (item->>'expired_days') ~ '^[0-9]+$'
           THEN (item->>'expired_days')::numeric ELSE 0 END>=7
      AND coalesce(item->>'cycle','')<>''
    ) SELECT account,substring(day,1,7) AS month,count(*) AS total
    FROM candidates JOIN operacional.alertad_v2_scope_accounts active ON active.account_sid=account
      AND active.revision=(SELECT revision FROM operacional.alertad_v2_scope_head WHERE singleton=1)
    GROUP BY account,month"""


def result(cursor, native, params=(), *, limit=11000):
    # All inputs to native originate in closed catalogs/constants, never HTTP text.
    if ' LIMIT ' not in native.upper():
        native += ' LIMIT ' + str(limit + 1)
    cursor.execute(native, params)
    names = tuple(getattr(column, 'name', None) or column[0] for column in cursor.description)
    rows = cursor.fetchall()
    if len(rows) > limit:
        raise CaptureSQLError('leitura_exige_paginacao')
    return Result(tuple(Record(names, row) for row in rows), len(rows))


class ReadStore:
    def __init__(self, cursor, kind):
        self.cursor, self.kind = cursor, kind

    def execute(self, sql, params=()):
        if sql == 'PRAGMA user_version' and self.kind == 'directory':
            return Result((Record(('user_version',), (2,)),), 1)
        native = QUERIES.get((self.kind, ' '.join(sql.split())))
        if native is None:
            raise CaptureSQLError('consulta_nao_catalogada')
        return result(self.cursor, native, params)


class ProjectionSource:
    def __init__(self, cursor, scope, health_reader):
        self.cursor, self.scope, self.health_reader = cursor, scope, health_reader

    @contextmanager
    def database(self, kind):
        if kind not in {'effects', 'directory'}:
            raise CaptureSQLError('store_divergente')
        yield ReadStore(self.cursor, kind)

    def health(self, *, now):
        return self.health_reader(now=now)

    def alert_months(self, start):
        return result(self.cursor, ALERT_MONTHS, (start,), limit=300000)

    def expiry_months(self, start):
        return result(self.cursor, EXPIRY_MONTHS, (start, start), limit=100000)
