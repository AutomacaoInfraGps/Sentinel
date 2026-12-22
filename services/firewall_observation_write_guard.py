"""Serialize primary and legacy firewall publishers before their table locks."""

ISOLATION_SQL = "SELECT pg_catalog.current_setting('transaction_isolation')"
LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1179995905,45)'
TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.firewall_observation_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.firewall_observation_runtime WHERE id=1)'


class FirewallWriteBlocked(ValueError):
    def __init__(self):
        super().__init__('Publicacao legada de firewalls bloqueada ou autoridade nao confirmada.')


def lock_firewall_writes(cursor):
    cursor.execute(ISOLATION_SQL)
    if cursor.fetchone() != ('read committed',):
        raise FirewallWriteBlocked()
    cursor.execute(LOCK_SQL)


def require_legacy_firewall_writer(cursor):
    lock_firewall_writes(cursor)
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool:
        raise FirewallWriteBlocked()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    row = cursor.fetchone()
    if (not isinstance(row, tuple) or len(row) != 1
            or type(row[0]) is not bool or row[0]):
        raise FirewallWriteBlocked()
