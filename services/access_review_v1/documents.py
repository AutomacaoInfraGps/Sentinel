"""Documentos finais preservados por execucao e exportacao restrita."""
from datetime import datetime, timezone
import json
from pathlib import Path
import os
import re
import shutil
import hashlib
from tempfile import SpooledTemporaryFile
from uuid import UUID
from zipfile import ZipFile, ZIP_DEFLATED
from zoneinfo import ZoneInfo
from filelock import FileLock
from .settings import AREAS, DATA_ROOT


def _final_name(area, name):
    if area == 'windows':
        return name in {'Auditoria Galaxia Servidores Windows - Teste Completo.docx', 'Usuarios AD - Ativos.xlsx',
                        'Revisao-Acessos-AD.docx', 'Usuarios-AD.xlsx'}
    return bool(re.fullmatch(rf'Revisao-{re.escape(area)}-\d{{8}}-\d{{6}}-?\d{{3}}\.docx', name))


def _directory(root, execution_id):
    from .storage import document_directory
    return document_directory(root, execution_id)


def approve_documents(root, area, documents, execution_id, **kwargs):
    lock = Path(root)/'runtime/document-publish.lock'
    lock.parent.mkdir(parents=True,exist_ok=True)
    with FileLock(str(lock)).acquire(timeout=30):
        return _approve_documents(root,area,documents,execution_id,**kwargs)


def _approve_documents(root, area, documents, execution_id, *, source_root=None, attribution=None, created_at=None):
    """Preserva uma copia final para nao perder o Windows na proxima rodada."""
    if area not in AREAS:
        raise ValueError('Área inválida.')
    documents = list(documents)
    if not documents or any(not _final_name(area, document.name) for document in documents):
        raise ValueError('Nenhum documento final reconhecido para aprovação.')
    from .storage import document_directory
    directory = document_directory(root, execution_id, attribution=attribution, created_at=created_at)
    registry = directory / 'manifest.json'
    try:
        record = json.loads(registry.read_text(encoding='utf-8'))
    except FileNotFoundError:
        created = datetime.fromtimestamp(created_at,timezone.utc) if created_at is not None else datetime.now(timezone.utc)
        record = {'id': str(UUID(str(execution_id))), 'created_at': created.isoformat(), 'documents': {}}
    if str(UUID(record['id'])) != str(UUID(str(execution_id))):
        raise ValueError('Índice pertence a outra execução.')
    if attribution is not None:
        from .attribution import validate_attribution
        record['attribution'] = validate_attribution(attribution)
        record['layout'] = 'flat-v2'
    output = (Path(source_root or root) / 'dados' / 'execucoes').resolve()
    if not output.is_relative_to(Path(root).resolve()):
        raise ValueError('Diretório de origem inválido.')
    for document in documents:
        if document.is_symlink() or not document.resolve().is_relative_to(output):
            raise ValueError('Documento fora da pasta de resultados.')
        relative = f'{AREAS[area][1]}/{document.name}'
        if record.get('layout') == 'flat-v2':
            from .storage import flat_document_path
            target = flat_document_path(root,directory,record,area,document.name)
        elif record.get('layout') == 'monthly-by-system':
            from .storage import monthly_document_path
            target = monthly_document_path(root,directory,area,document.name)
        else:
            target = directory / relative
        if not target.resolve().is_relative_to(Path(root).resolve()):
            raise ValueError('Destino inválido.')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(document, target)
        stat = target.stat()
        record['documents'][relative] = {
            'area': area, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}
        if record.get('layout') == 'flat-v2':
            from .storage import SYSTEM_NAMES
            record['documents'][relative].update(path=target.relative_to(Path(root)).as_posix(),
                download_name=target.name if attribution['trigger']=='monthly' else SYSTEM_NAMES[area]+document.suffix,
                sha256=hashlib.sha256(target.read_bytes()).hexdigest())
    directory.mkdir(parents=True, exist_ok=True)
    if record.get('layout') == 'flat-v2' and record['attribution']['trigger'] == 'manual':
        publish_manual_archive(root,record)
    temporary = registry.with_suffix('.tmp')
    temporary.write_text(json.dumps(record), encoding='utf-8')
    os.replace(temporary, registry)


def publish_manual_archive(root, record):
    from .storage import manual_archive_path, stored_document_path, document_directory, inside, SYSTEM_NAMES
    target = manual_archive_path(root,record)
    directory = document_directory(root,record['id'],attribution=record['attribution'])
    target.parent.mkdir(parents=True,exist_ok=True)
    temporary = inside(root,target.with_suffix('.zip.tmp'))
    names = set()
    try:
        with ZipFile(temporary,'w',ZIP_DEFLATED) as archive:
            for relative,metadata in record['documents'].items():
                name = metadata['download_name']
                expected=SYSTEM_NAMES[metadata['area']]+Path(relative).suffix
                if name != expected or name in names or Path(name).name != name or '/' in name or '\\' in name:
                    raise ValueError('Nome de documento duplicado ou inválido.')
                names.add(name)
                source = stored_document_path(root,directory,record,metadata['area'],Path(relative).name)
                archive.write(source,arcname=name)
        os.replace(temporary,target)
    finally:
        temporary.unlink(missing_ok=True)
    stat=target.stat()
    record['archive'] = dict(path=target.relative_to(Path(root)).as_posix(),size=stat.st_size,
                            mtime_ns=stat.st_mtime_ns,sha256=hashlib.sha256(target.read_bytes()).hexdigest())


def published_document(root, execution_id, area, name):
    directory = _directory(root,execution_id)
    record = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    relative = f'{AREAS[area][1]}/{name}'
    if relative not in record['documents'] or not _final_name(area,name):
        raise ValueError('Documento não registrado.')
    from .storage import stored_document_path
    return stored_document_path(root,directory,record,area,name)


def list_document_executions(root=DATA_ROOT):
    result = []
    base = Path(root).resolve()
    from .storage import manifests
    for path in manifests(base):
        try:
            if not path.resolve().is_relative_to(base):
                continue
            item = json.loads(path.read_text(encoding='utf-8'))
            execution_id = str(UUID(item['id']))
            if str(UUID(path.parent.name)) != execution_id or not item['documents']:
                continue
            date = datetime.fromisoformat(item['created_at']).astimezone(ZoneInfo('America/Sao_Paulo'))
            areas = sorted({AREAS[doc['area']][0] for doc in item['documents'].values()})
            area_options = [{'id': area, 'label': label} for area, (label, _) in AREAS.items()
                            if any(doc['area'] == area for doc in item['documents'].values())]
            result.append({'id': execution_id, 'label': date.strftime('RevAcc_%Y-%m-%d_%H:%M:%S'),
                           'created_at': item['created_at'], 'count': len(item['documents']), 'areas': areas,
                           'area_options': area_options})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(result, key=lambda item: item['created_at'], reverse=True)


def build_documents_zip(root=DATA_ROOT, *, execution_id, audit_ids=None):
    if audit_ids is not None and (not isinstance(audit_ids, list) or not audit_ids or
            any(area not in AREAS for area in audit_ids) or len(set(audit_ids)) != len(audit_ids)):
        raise ValueError('Selecione uma ou mais áreas válidas.')
    root = Path(root).resolve()
    directory = _directory(root, execution_id)
    archive = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode='w+b')
    try:
        with FileLock(str(root / 'execution.lock')).acquire(timeout=0):
            record = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
            archive.review_download_name = f'RevAcc_{execution_id}.zip'
            if record.get('layout') == 'flat-v2':
                from .storage import manual_archive_path, record_date
                archive.review_download_name = (manual_archive_path(root,record).name
                    if record['attribution']['trigger']=='manual' else f'RevisaoMensal_{record_date(record):%Y%m%d}.zip')
            if record.get('archive'):
                from .storage import manual_archive_path
                saved = manual_archive_path(root,record)
                metadata = record['archive']
                stat = saved.stat()
                if (saved.is_symlink() or stat.st_size != metadata['size'] or stat.st_mtime_ns != metadata['mtime_ns']
                        or hashlib.sha256(saved.read_bytes()).hexdigest() != metadata['sha256']):
                    raise ValueError('Arquivo ZIP alterado após publicação.')
            available = {doc['area'] for doc in record['documents'].values()}
            if audit_ids and not set(audit_ids).issubset(available):
                raise FileNotFoundError('A execução não possui todos os documentos selecionados.')
            count = 0
            with ZipFile(archive, 'w', ZIP_DEFLATED) as bundle:
                for relative, approved in record['documents'].items():
                    area = approved['area']
                    if audit_ids is not None and area not in audit_ids:
                        continue
                    name = Path(relative).name
                    if area not in AREAS or relative != f'{AREAS[area][1]}/{name}' or not _final_name(area,name):
                        raise ValueError('Registro de documento inválido.')
                    from .storage import stored_document_path
                    document = stored_document_path(root,directory,record,area,name)
                    if document.is_symlink() or not document.resolve().is_relative_to(root):
                        raise ValueError('Documento inválido.')
                    stat = document.stat()
                    if stat.st_size != approved['size'] or stat.st_mtime_ns != approved['mtime_ns']:
                        raise ValueError('Documento alterado após aprovação.')
                    if approved.get('sha256') and hashlib.sha256(document.read_bytes()).hexdigest() != approved['sha256']:
                        raise ValueError('Conteúdo do documento alterado após aprovação.')
                    archive_name=relative
                    if record.get('layout') == 'flat-v2':
                        from .storage import SYSTEM_NAMES
                        archive_name = document.name if record['attribution']['trigger']=='monthly' else SYSTEM_NAMES[area]+document.suffix
                    bundle.write(document, arcname=archive_name)
                    count += 1
            if not count:
                raise FileNotFoundError('Nenhum documento aprovado nesta execução.')
        archive.seek(0)
        return archive
    except Exception:
        archive.close()
        raise
