"""Serialize primary and legacy UniFi writers before their table locks."""

ISOLATION_SQL = "SELECT pg_catalog.current_setting('transaction_isolation')"
LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1179995906,49)'
TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.unifi_observation_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.unifi_observation_runtime WHERE id=1)'


class UniFiWriteBlocked(ValueError):
    def __init__(self):
        super().__init__('Publicacao legada de UniFi bloqueada ou autoridade nao confirmada.')


def lock_unifi_writes(cursor):
    cursor.execute(ISOLATION_SQL)
    if cursor.fetchone() != ('read committed',):
        raise UniFiWriteBlocked()
    cursor.execute(LOCK_SQL)


def require_legacy_unifi_writer(cursor):
    lock_unifi_writes(cursor)
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool:
        raise UniFiWriteBlocked()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool or row[0]:
        raise UniFiWriteBlocked()
