"""Outbox mensal local; o transporte e a autenticação pertencem ao conector do PAD."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from filelock import FileLock
from .attribution import validate_attribution
from .documents import _final_name
from .persistence import JobStore
from .settings import AREAS, DATA_ROOT
from .storage import (MONTHS, MONTHLY_AREAS, document_directory, inside,
                      record_date, stored_document_path)


class PublicationError(ValueError):
    @property
    def code(self):
        return self.args[0]


def _hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def _folder(root, execution_id):
    return inside(root, Path(root) / 'runtime/sharepoint' / str(UUID(str(execution_id))))


def configuration(root):
    from services.access_review_configuration_storage import read_optional
    inside(root,Path(root)/'config/sharepoint.json')
    try:
        config = read_optional(root,'sharepoint')
    except ValueError:
        raise PublicationError('SHAREPOINT_CONFIG') from None
    if config is None:
        return None
    if not isinstance(config, dict) or type(config.get('enabled')) is not bool:
        raise PublicationError('SHAREPOINT_CONFIG')
    if not config['enabled']:
        return None
    site = config.get('site_url', '')
    parsed = urlsplit(site)
    if (parsed.scheme != 'https' or not parsed.hostname or
            not parsed.hostname.endswith('.sharepoint.com') or parsed.port not in (None, 443) or
            parsed.username or parsed.password or parsed.query or parsed.fragment or
            any(char.isspace() or ord(char) < 32 for char in site)):
        raise PublicationError('SHAREPOINT_CONFIG')
    parts = config.get('folder_path', '').split('/')
    if (not parts or any(not part or part in ('.', '..') or
            any(char in part for char in '\\:*?"<>|%#') or
            any(ord(char) < 32 for char in part) for part in parts)):
        raise PublicationError('SHAREPOINT_CONFIG')
    return dict(site_url=site.rstrip('/'), folder_path='/'.join(parts))


def _event(root, identifier, code, status, message):
    JobStore(root).append_event(identifier, 'sharepoint', status, f'[{code}] {message}')


def prepare(execution_id, root=DATA_ROOT):
    """Congela somente documentos registrados, íntegros e de uma mensal encerrada."""
    root = Path(root).resolve()
    identifier = str(UUID(str(execution_id)))
    config = configuration(root)
    if config is None:
        return {'state': 'disabled', 'files': []}
    job = JobStore(root).get(identifier)
    if (not job or job.get('status') != 'completed' or
            job.get('meta', {}).get('outcome') not in ('success', 'warning') or
            validate_attribution(job['meta']['attribution'])['trigger'] != 'monthly'):
        raise PublicationError('SHAREPOINT_SCOPE')
    directory = document_directory(root, identifier)
    record = json.loads(inside(root, directory / 'manifest.json').read_text(encoding='utf-8'))
    if (record.get('id') != identifier or
            validate_attribution(record['attribution'])['trigger'] != 'monthly'):
        raise PublicationError('SHAREPOINT_SCOPE')
    folder = _folder(root, identifier)
    folder.mkdir(parents=True, exist_ok=True)
    with FileLock(str(folder / 'publication.lock')).acquire(timeout=10):
        target = inside(root, folder / 'publication.json')
        if target.exists():
            plan = json.loads(target.read_text(encoding='utf-8'))
            if plan['destination'] != config:
                raise PublicationError('SHAREPOINT_DESTINATION_CHANGED')
            for item in plan['files']:
                source = inside(root, Path(item['local_path']))
                if source.parent != folder or _hash(source) != item['sha256']:
                    raise PublicationError('SHAREPOINT_INTEGRITY')
            return plan
        date = record_date(record)
        files = []
        for relative, metadata in sorted(record['documents'].items()):
            area, name = metadata['area'], Path(relative).name
            if (area not in AREAS or relative != f'{AREAS[area][1]}/{name}' or
                    not _final_name(area, name) or not metadata.get('sha256')):
                raise PublicationError('SHAREPOINT_DOCUMENT')
            source = inside(root, stored_document_path(root, directory, record, area, name))
            stat = source.stat()
            if (stat.st_size != metadata['size'] or stat.st_mtime_ns != metadata['mtime_ns'] or
                    _hash(source) != metadata['sha256']):
                raise PublicationError('SHAREPOINT_INTEGRITY')
            key = hashlib.sha256(relative.encode()).hexdigest()[:24]
            snapshot = inside(root, folder / (key + source.suffix))
            # Exclusive creation avoids silently replacing an interrupted snapshot.
            if not snapshot.exists():
                import shutil
                temporary = inside(root, snapshot.with_suffix('.staging'))
                with source.open('rb') as original, temporary.open('wb') as copy:
                    shutil.copyfileobj(original, copy)
                if _hash(temporary) != metadata['sha256']:
                    raise PublicationError('SHAREPOINT_INTEGRITY')
                temporary.replace(snapshot)
            if _hash(snapshot) != metadata['sha256']:
                raise PublicationError('SHAREPOINT_INTEGRITY')
            remote_name = source.stem
            if not remote_name.endswith(UUID(identifier).hex):
                remote_name += '_' + UUID(identifier).hex
            files.append(dict(id=key, area=area, local_path=str(snapshot),
                              name=remote_name + source.suffix,
                              folder=f'{config["folder_path"]}/{date.year}/{MONTHS[date.month-1]}/{MONTHLY_AREAS[area]}',
                              size=stat.st_size, sha256=metadata['sha256'], state='pending'))
        if not files:
            raise PublicationError('SHAREPOINT_NO_DOCUMENTS')
        plan = dict(execution_id=identifier, destination=config, state='pending', files=files)
        _save(target, plan)
    _event(root, identifier, 'SHAREPOINT_PENDING', 'warning',
           'Documentos locais preservados; publicação mensal aguardando confirmação do Power Automate.')
    return plan


def confirm(execution_id, file_id, verified_file, root=DATA_ROOT):
    """Confirma por SHA-256 a cópia baixada pelo conector após o envio."""
    root = Path(root).resolve()
    identifier = str(UUID(str(execution_id)))
    folder = _folder(root, identifier)
    with FileLock(str(folder / 'publication.lock')).acquire(timeout=10):
        target = inside(root, folder / 'publication.json')
        plan = json.loads(target.read_text(encoding='utf-8'))
        item = next((item for item in plan['files'] if item['id'] == file_id), None)
        if item is None:
            raise PublicationError('SHAREPOINT_DOCUMENT')
        # PAD writes the downloaded copy to this exact derived location.
        expected = inside(root, folder / (file_id + '.verified'))
        if Path(verified_file).absolute() != expected or expected.is_symlink() or _hash(expected) != item['sha256']:
            raise PublicationError('SHAREPOINT_REMOTE_INTEGRITY')
        item.update(state='confirmed', confirmed_at=datetime.now(timezone.utc).isoformat())
        plan['state'] = 'confirmed' if all(item['state'] == 'confirmed' for item in plan['files']) else 'pending'
        _save(target, plan)
        expected.unlink()
    _event(root, identifier, 'SHAREPOINT_CONFIRMED' if plan['state'] == 'confirmed' else 'SHAREPOINT_FILE_CONFIRMED',
           'completed', 'Cópia recebida pelo conector conferida por SHA-256; arquivos locais preservados.')
    return plan


def pending(execution_id, root=DATA_ROOT):
    identifier = str(UUID(str(execution_id)))
    _event(root, identifier, 'SHAREPOINT_UPLOAD_PENDING', 'warning',
           'Envio ou conferência no SharePoint não concluídos. Reenvie os documentos sem repetir a coleta.')


def queue_if_enabled(execution_id, root=DATA_ROOT):
    try:
        return prepare(execution_id, root)
    except Exception as exc:
        code = exc.code if isinstance(exc, PublicationError) else 'SHAREPOINT_PREPARATION_FAILED'
        logging.getLogger(__name__).warning('execution=%s code=%s exception_type=%s',
                                           execution_id, code, type(exc).__name__)
        try:
            pending(execution_id, root)
        except Exception as event_error:
            logging.getLogger(__name__).warning('code=SHAREPOINT_EVENT_FAILED exception_type=%s', type(event_error).__name__)
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'confirm', 'pending'))
    parser.add_argument('--execution-id', required=True, type=lambda value: str(UUID(value)))
    parser.add_argument('--file-id')
    parser.add_argument('--verified-file')
    args = parser.parse_args()
    try:
        if args.action == 'prepare':
            result = prepare(args.execution_id)
        elif args.action == 'confirm':
            if not args.file_id or not args.verified_file:
                parser.error('confirm exige --file-id e --verified-file.')
            result = confirm(args.execution_id, args.file_id, args.verified_file)
        else:
            pending(args.execution_id)
            result = {'state': 'pending'}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        code = exc.code if isinstance(exc, PublicationError) else 'SHAREPOINT_PUBLICATION_FAILED'
        logging.getLogger(__name__).warning('code=%s exception_type=%s', code, type(exc).__name__)
        print(json.dumps({'state': 'pending', 'code': code,
                          'message': 'Publicação pendente. Confira a configuração e o log; documentos locais preservados.'},
                         ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
