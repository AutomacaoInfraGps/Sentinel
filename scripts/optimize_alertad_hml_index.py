"""Optional HML-only SQLite index. Does not change rows, checkpoints or schema version."""
from contextlib import closing
import argparse
from datetime import datetime
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from uuid import uuid4

INDEX = 'idx_auth_failure_window_cover'
INDEX_SQL = (
    'CREATE INDEX idx_auth_failure_window_cover ON authentication_events'
    "(account_sid,occurred_at_utc,event_id,ip_address,workstation) WHERE outcome='failure'"
)


def validate(connection):
    if connection.execute('PRAGMA user_version').fetchone()[0] != 7:
        raise ValueError('requires_hml_schema_7')
    mode = connection.execute(
        "SELECT value FROM runtime_metadata WHERE key='database_mode'"
    ).fetchone()
    if mode is None or mode[0] != 'dry_run':
        raise ValueError('requires_dry_run_database')
    existing = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (INDEX,)
    ).fetchone()
    if existing:
        raise ValueError('index_already_exists_do_not_reapply')
    names = {row[1] for row in connection.execute('PRAGMA table_info(authentication_events)')}
    if not {'account_sid', 'occurred_at_utc', 'event_id', 'ip_address', 'workstation', 'outcome'} <= names:
        raise ValueError('incompatible_authentication_columns')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--check', action='store_true')
    modes.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    expected = Path(r'C:\AlertAD-Test\data\coleta-smoke.db')
    database = expected.resolve(strict=True)
    if os.path.normcase(str(database)) != os.path.normcase(str(expected)):
        raise ValueError('redirected_hml_database_not_allowed')
    if database.stat().st_nlink != 1:
        raise ValueError('hard_link_not_allowed')
    uri = database.as_uri() + ('?mode=rw' if args.apply else '?mode=ro')
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
        if args.check:
            connection.execute('PRAGMA query_only=ON')
        validate(connection)
    free = shutil.disk_usage(database.parent).free
    required = database.stat().st_size * 2 + 256 * 1024 * 1024
    if free < required:
        raise ValueError('insufficient_space_for_backup_and_index')
    print('HML schema 7 / dry_run: OK. Optional index absent.')
    print('Free disk GiB: %.2f' % (free / 1024 ** 3), flush=True)
    if args.check:
        print('CHECK ONLY: no database or file changed.')
        return

    sys.path.insert(0, r'C:\AlertAD-Test\app\src')
    from alertad.worker import WorkerInstanceLock
    with WorkerInstanceLock(database):
        with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True, timeout=5)) as connection:
            validate(connection)
            destination = Path(r'C:\AlertAD-Test\backups') / (
                'before-auth-index-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8]
            )
            destination.mkdir(parents=True, exist_ok=False)
            backup = destination / 'coleta-smoke.db'
            print('Creating consistent SQLite backup: ' + str(backup), flush=True)
            with closing(sqlite3.connect(backup)) as copy:
                connection.backup(copy)
                if copy.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('backup_integrity_check_failed')
            print('Backup OK. Creating index; this may take several minutes.', flush=True)
            try:
                connection.execute('BEGIN IMMEDIATE')
                validate(connection)
                connection.execute(INDEX_SQL)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            print('INDEX CREATED. Rows, checkpoints and schema version preserved.', flush=True)
            print('Backup: ' + str(backup), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print('OPTIMIZATION STOPPED: ' + detail, flush=True)
        raise SystemExit(1)
