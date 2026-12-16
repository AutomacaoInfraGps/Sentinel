"""Shared fence for native connectivity authority and legacy projection writers."""

from scripts.database.import_firewall_cache import ImportErrorSafe

LOCK_SQL = 'SELECT pg_catalog.pg_try_advisory_xact_lock(1229147472,29)'
TABLE_SQL = "SELECT pg_catalog.to_regclass('operacional.server_observation_runtime') IS NOT NULL"
PRIMARY_SQL = 'SELECT EXISTS(SELECT 1 FROM operacional.server_observation_runtime WHERE id=1)'


class ServerObservationWriteBlocked(ImportErrorSafe):
    def __init__(self):
        super().__init__('Publicacao legada de conectividade nao autorizada ou estado SQL indisponivel.')


def lock_observation_writes(cursor):
    from services.regional_structure_write_guard import lock_regional_writes
    lock_regional_writes(cursor)
    cursor.execute(LOCK_SQL)
    row = cursor.fetchone()
    if row != (True,) or type(row[0]) is not bool:
        raise ServerObservationWriteBlocked()


def require_legacy_writer(cursor):
    lock_observation_writes(cursor)
    cursor.execute(TABLE_SQL)
    row = cursor.fetchone()
    if row not in ((True,), (False,)) or type(row[0]) is not bool:
        raise ServerObservationWriteBlocked()
    if not row[0]:
        return
    cursor.execute(PRIMARY_SQL)
    row = cursor.fetchone()
    if row != (False,) or type(row[0]) is not bool:
        raise ServerObservationWriteBlocked()
