"""Explicit offline snapshot of V2 state only, never a legacy DB migration."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import time
from uuid import uuid4

from .instance import instance_lock


DATABASES = (('capture.db', 0x41445632, (3,)), ('effects.db', 0x41444532, (1,2)), ('directory.db', 0x41445432, (1,2)))


def local_path(path):
    path = Path(path).absolute()
    if str(path).startswith(('\\\\', '//')):
        raise ValueError('local backup path required')
    for part in (path, *path.parents):
        if part.exists():
            info = part.lstat()
            if part.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('redirected backup path is not supported')
    return path.resolve()


def backup_state(state_directory, backup_root):
    state, backup_root = local_path(state_directory), local_path(backup_root)
    if not state.is_dir() or backup_root == state or state in backup_root.parents:
        raise ValueError('backup requires existing state and a separate destination')
    with instance_lock(state/'instance.lock'), instance_lock(state/'directory.instance.lock'):
        health_path = state/'health.json'
        if health_path.stat().st_size > 65536:
            raise ValueError('invalid health size')
        health = json.loads(health_path.read_text(encoding='utf-8'))
        if health.get('status') != 'stopped' or health.get('directory', {}).get('status', 'stopped') != 'stopped':
            raise ValueError('backup requires completed V2 run')
        files = []
        for name, application_id, versions in DATABASES:
            path = state/name
            if name == 'directory.db' and not path.exists():
                continue
            if local_path(path) != path or path.stat().st_nlink != 1:
                raise ValueError('direct V2 database required')
            with path.open('rb') as stream:
                header = stream.read(72)
            if header[:16] != b'SQLite format 3\0' or int.from_bytes(header[68:72], 'big') != application_id:
                raise ValueError('foreign database refused')
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=0.2)) as source:
                version=source.execute('PRAGMA user_version').fetchone()[0]
                if version not in versions:
                    raise ValueError('unsupported V2 backup schema')
            files.append((path, application_id, version))
        total = sum(path.stat().st_size for path, _, _ in files)
        existing_parent = next(part for part in (backup_root, *backup_root.parents) if part.exists())
        if shutil.disk_usage(existing_parent).free < total*2 + 256*1024**2:
            raise ValueError('insufficient backup reserve')
        backup_root.mkdir(parents=True, exist_ok=True)
        destination = backup_root/('alertad-v2-before-recovery-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
        destination.mkdir(exist_ok=False)
        deadline = time.monotonic() + 60
        manifest = []
        for path, application_id, version in files:
            partial = destination/(path.name+'.partial')
            target = destination/path.name
            if partial.parent.resolve() != destination.resolve() or target.parent.resolve() != destination.resolve():
                raise ValueError('backup target escaped destination')
            # No existing target is opened or overwritten.
            partial.touch(exist_ok=False)
            def progress(*args):
                if time.monotonic() > deadline:
                    raise TimeoutError('backup deadline exceeded')
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=0.2)) as source, \
                    closing(sqlite3.connect(partial)) as copy:
                if source.execute('PRAGMA user_version').fetchone()[0] != version:
                    raise ValueError('unsupported V2 backup schema')
                source.backup(copy, pages=256, progress=progress, sleep=0.05)
                copy.set_progress_handler(lambda: int(time.monotonic()>deadline), 1000)
                if copy.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('backup integrity check failed')
                if copy.execute('PRAGMA application_id').fetchone()[0] != application_id:
                    raise ValueError('backup identity mismatch')
            partial.rename(target)
            digest = hashlib.sha256()
            with target.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024**2), b''):
                    digest.update(chunk)
            manifest.append({'file':path.name, 'schema':version, 'sha256':digest.hexdigest()})
        (destination/'manifest.json').write_text(json.dumps({'status':'complete', 'databases':manifest}, indent=2), encoding='utf-8')
        return {'status':'OK', 'backup_directory':str(destination),
                'databases':[row['file'] for row in manifest], 'source_changed':False,
                'worker_started':False, 'messages_sent':False}
