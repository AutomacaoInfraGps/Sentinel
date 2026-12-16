"""Serialize primary and legacy FortiManager VPN writers before their table locks."""

ISOLATION_SQL = "SELECT pg_catalog.current_setting('transaction_isolation')"
LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1179995906,48)'
TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.vpn_observation_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.vpn_observation_runtime WHERE id=1)'


class VPNWriteBlocked(ValueError):
    def __init__(self):
        super().__init__('Publicacao legada de VPNs bloqueada ou autoridade nao confirmada.')


def lock_vpn_writes(cursor):
    cursor.execute(ISOLATION_SQL)
    if cursor.fetchone() != ('read committed',):
        raise VPNWriteBlocked()
    cursor.execute(LOCK_SQL)


def require_legacy_vpn_writer(cursor):
    lock_vpn_writes(cursor)
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool:
        raise VPNWriteBlocked()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool or row[0]:
        raise VPNWriteBlocked()
