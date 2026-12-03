"""OS-held single-owner lock. A stale file is harmless after its owner exits."""
from contextlib import contextmanager
import os
from pathlib import Path


class InstanceAlreadyRunning(RuntimeError):
    pass


@contextmanager
def instance_lock(path):
    path = Path(path)
    if path.exists():
        info = path.lstat()
        if path.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400 or info.st_nlink != 1:
            raise ValueError('redirected instance lock is not supported')
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b'0')
        os.lseek(descriptor, 0, os.SEEK_SET)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            raise InstanceAlreadyRunning('V2 state already has an owner') from None
        yield
    finally:
        os.close(descriptor)
