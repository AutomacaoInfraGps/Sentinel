"""Local SQLite lifecycle shared by the isolated V2 stores."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3


class ForeignDatabase(ValueError):
    pass


class LocalDatabase:
    """One thread owns a connection. Subclasses define their own identity/schema."""
    application_id: int
    def __init__(self, path: str | Path, *, busy_timeout_ms: int = 100):
        if type(busy_timeout_ms) is not int or not 0 <= busy_timeout_ms <= 5000:
            raise ValueError('invalid busy timeout')
        original = Path(path).absolute()
        if str(original).startswith(('\\\\', '//')) or str(original.resolve()).startswith(('\\\\', '//')):
            raise ValueError('journal requires a direct local path')
        for component in (original, *original.parents):
            try:
                metadata = component.lstat()
            except FileNotFoundError:
                continue
            if component.is_symlink() or getattr(metadata, 'st_file_attributes', 0) & 0x400:
                raise ValueError('redirected journal path is not supported')
        # Windows 8.3 names are aliases, not redirects; normalize those safely.
        original = original.resolve()
        if os.name == 'nt':
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(original.anchor) in {0, 1, 4}:
                raise ValueError('journal requires confirmed local storage')
        original.parent.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            descriptor = os.open(original, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            created = True
        except FileExistsError:
            if original.stat().st_nlink != 1:
                raise ForeignDatabase('hard-linked journal is not supported')
            # Inspect only the fixed header before allowing SQLite recovery. A
            # hot journal of OUR database may need write recovery before SELECT.
            with original.open('rb') as stream:
                header = stream.read(72)
            if header[:16] != b'SQLite format 3\0' or int.from_bytes(header[68:72], 'big') != self.application_id:
                raise ForeignDatabase('not an AlertAD V2 capture journal')
        self.path = original
        self._connection = sqlite3.connect(original, timeout=busy_timeout_ms / 1000, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        try:
            self._connection.execute('PRAGMA foreign_keys=ON')
            self._connection.execute('PRAGMA busy_timeout=' + str(busy_timeout_ms))
            if created:
                self._connection.execute('PRAGMA journal_mode=DELETE')
                self._connection.execute('PRAGMA synchronous=FULL')
                self._initialize()
            else:
                self._validate()
                self._connection.execute('PRAGMA synchronous=FULL')
        except BaseException:
            self.close()
            raise

    def close(self):
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _commit(self):
        self._connection.commit()

    @contextmanager
    def _transaction(self):
        try:
            self._connection.execute('BEGIN IMMEDIATE')
            yield
            self._commit()
        except BaseException:
            if self._connection.in_transaction:
                self._connection.rollback()
            raise

    def _one(self, sql, params=()):
        cursor = self._connection.execute(sql, params)
        try:
            return cursor.fetchone()
        finally:
            cursor.close()

