"""Serialize baseline writers and require the current primary capture after initialization."""

from services.admin_baseline_repository import AdminBaselineError

LOCK_KEY = (0x41444D01, 16)
TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.admin_baseline_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.admin_baseline_runtime WHERE id=1)'


def lock_baseline_writes(cursor):
    cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK_KEY)
    if cursor.fetchone() != (True,):
        raise AdminBaselineError('conflito')


def require_legacy_baseline_writer(cursor):
    # Caller must hold LOCK_KEY in a READ COMMITTED transaction, before table locks.
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool:
        raise AdminBaselineError()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    if cursor.fetchone() != (False,):
        raise AdminBaselineError('conflito')


def require_current_baseline_writer(cursor, snapshot):
    capture = snapshot.baseline_source
    if capture is None or capture.revision is None:
        require_legacy_baseline_writer(cursor)
        return
    from services.admin_baseline_repository import READ_SQL, _decode
    from services.admin_baseline_projection import baseline_bytes
    cursor.execute(READ_SQL)
    current = _decode(cursor.fetchone())
    if current.revision != capture.revision or baseline_bytes(current.payload) != capture.content:
        raise AdminBaselineError('conflito')
    approved = tuple(sorted((key, account) for key, accounts in current.payload.items() for account in accounts))
    keys = {row[0] for row in snapshot.catalog.devices if row[6]}
    if approved != snapshot.catalog.approved or keys != set(current.payload):
        raise AdminBaselineError('conflito')
