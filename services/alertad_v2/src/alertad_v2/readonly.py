from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time


@contextmanager
def read_database(path, application_id, versions=(1,), *, seconds=2):
    path=Path(path).resolve(strict=True)
    with path.open('rb') as stream:
        header=stream.read(72)
    if header[:16]!=b'SQLite format 3\0' or int.from_bytes(header[68:72],'big')!=application_id:
        raise ValueError('unexpected V2 database identity')
    connection=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=0.1)
    connection.row_factory=sqlite3.Row
    try:
        connection.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+seconds
        connection.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        if connection.execute('PRAGMA user_version').fetchone()[0] not in versions:
            raise ValueError('unsupported V2 read schema')
        connection.execute('BEGIN')
        yield connection
    finally:
        connection.close()
