"""Keep legacy admin writers out after primary initialization under the shared lock."""

from services.admin_baseline_write_guard import LOCK_KEY
from services.admin_observation_repository import AdminObservationError

TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.admin_observation_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.admin_observation_runtime WHERE id=1)'


def lock_observation_writes(cursor):
    cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK_KEY)
    row = cursor.fetchone()
    if row != (True,) or type(row[0]) is not bool:
        raise AdminObservationError('conflito')


def require_legacy_observation_writer(cursor):
    # Caller holds LOCK_KEY in READ COMMITTED, before touching any legacy table.
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool:
        raise AdminObservationError()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    row = cursor.fetchone()
    if row != (False,) or type(row[0]) is not bool:
        raise AdminObservationError('conflito')
