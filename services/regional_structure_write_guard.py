"""Cooperative transaction fence for server catalog writers and regional authority."""

LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1936027252,39)'
ISOLATION_SQL = "SELECT pg_catalog.current_setting('transaction_isolation')"
TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.estrutura_regional_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.estrutura_regional_runtime WHERE id=1)'


class RegionalWriteBlocked(ValueError):
    def __init__(self):
        super().__init__('Gravacao legada regional nao autorizada ou estado SQL nao confirmado.')


def lock_regional_writes(cursor):
    """Must precede aggregate/table locks; caller owns transaction and timeouts."""
    cursor.execute(ISOLATION_SQL)
    if cursor.fetchone() != ('read committed',):
        raise RegionalWriteBlocked()
    cursor.execute(LOCK_SQL)


def require_legacy_server_writer(cursor):
    lock_regional_writes(cursor)
    # This code must also run before migration 039 exists. Never inspect its payload.
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if not isinstance(row, tuple) or len(row) != 1 or type(row[0]) is not bool:
        raise RegionalWriteBlocked()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    row = cursor.fetchone()
    if (not isinstance(row, tuple) or len(row) != 1
            or type(row[0]) is not bool or row[0]):
        raise RegionalWriteBlocked()
