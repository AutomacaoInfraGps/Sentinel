"""Diretórios por origem; compatibilidade de leitura com documentos anteriores."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import re
from uuid import UUID
from zoneinfo import ZoneInfo
from .attribution import validate_attribution

MONTHS = ('Jan','Fev','Mar','Abr','Mai','Jun','Jul','Ago','Set','Out','Nov','Dez')
MONTHLY_AREAS = {'windows':'Servidores Windows','linux':'Linux',
                 'admanager':'ADManager','firewalls':'Firewall'}
LEGACY_MONTHLY_AREAS = {'windows':'Revisão Windows','linux':'Revisão Linux',
                        'admanager':'Revisão ADManager','firewalls':'Revisão Firewalls'}
SYSTEM_NAMES = {'windows':'Windows','linux':'Linux','admanager':'ADManager','firewalls':'Firewall'}


def inside(root, path):
    root, path = Path(root).resolve(), Path(path)
    if path.is_symlink() or path.resolve() == root or not path.resolve().is_relative_to(root):
        raise ValueError('Diretório fora da instância de revisão.')
    return path


def document_base(root):
    return inside(root, Path(root) / 'dados/documentos')


def write_manifest(root, directory, record):
    directory=inside(root,Path(directory))
    directory.mkdir(parents=True,exist_ok=True)
    target=inside(root,directory/'manifest.json')
    temporary=inside(root,directory/'manifest.tmp')
    temporary.write_text(json.dumps(record,ensure_ascii=False),encoding='utf-8')
    temporary.replace(target)


def manifests(root):
    base = document_base(root)
    seen = set()
    sources = [(Path(root)/'runtime/r', '*/manifest.json')]
    sources += [(base, pattern) for pattern in ('*/manifest.json', 'RevisoesManuais/*/manifest.json', '[0-9][0-9][0-9][0-9]/*/manifest.json',
                    '[0-9][0-9][0-9][0-9]/*/.execucoes/*/manifest.json')]
    for folder,pattern in sources:
        for path in folder.glob(pattern):
            try:
                inside(root, path)
                identifier = str(UUID(path.parent.name))
                if identifier not in seen:
                    seen.add(identifier)
                    yield path
            except ValueError:
                continue


def document_directory(root, identifier, *, attribution=None, created_at=None):
    identifier = str(UUID(str(identifier)))
    base = document_base(root)
    if attribution is not None:
        validate_attribution(attribution)
        return inside(root, Path(root)/'runtime/r'/identifier)
    # Índice não é derivado de parâmetros do cliente; procura somente as estruturas permitidas.
    choices = [Path(root)/'runtime/r'/identifier, base / 'RevisoesManuais' / identifier, base / identifier]
    choices += [month/'.execucoes'/identifier for year in base.glob('[0-9][0-9][0-9][0-9]')
                for month in year.iterdir() if month.name in MONTHS and month.is_dir()]
    choices += [year / identifier for year in base.glob('[0-9][0-9][0-9][0-9]') if year.is_dir()]
    for choice in choices:
        inside(root, choice)
        if (choice / 'manifest.json').is_file():
            return choice
    return inside(root, base / identifier)  # Compatibilidade para entradas antigas sem autoria.


def record_date(record):
    return datetime.fromisoformat(record['created_at']).astimezone(ZoneInfo('America/Sao_Paulo'))


def manual_archive_path(root, record):
    identifier = str(UUID(record['id']))
    return inside(root,document_base(root)/'RevisoesManuais'/f'{identifier}_{record_date(record):%Y%m%d_%H%M}.zip')


def monthly_document_path(root, directory, area, name, record=None):
    if record is None:  # Read compatibility for the previous layout.
        directory = inside(root,directory)
        if directory.parent.name != '.execucoes' or directory.parent.parent.name not in MONTHS:
            raise ValueError('Índice mensal inválido.')
        return inside(root,directory.parents[1]/LEGACY_MONTHLY_AREAS[area]/directory.name/name)
    date = record_date(record)
    return inside(root,document_base(root)/str(date.year)/MONTHS[date.month-1]/MONTHLY_AREAS[area]/
                  f'{SYSTEM_NAMES[area]}_RevisaoMensal_{date:%Y%m%d}{Path(name).suffix}')


def flat_document_path(root, directory, record, area, name):
    """All public destinations are derived from trusted identity/date, never manifest paths."""
    if record['attribution']['trigger'] == 'manual':
        index = document_directory(root,record['id'],attribution=record['attribution'])
        return inside(root,index/'docs'/area/name)
    preferred = monthly_document_path(root,directory,area,name,record)
    alternative = preferred.with_name(preferred.stem+'_'+UUID(record['id']).hex+preferred.suffix)
    from .settings import AREAS
    metadata = record.get('documents',{}).get(f'{AREAS[area][1]}/{name}',{})
    owned = metadata.get('path')
    if owned:
        current = inside(root,Path(root)/owned)
        if current not in (preferred,alternative):
            raise ValueError('Destino mensal não pertence à revisão.')
        return current
    return alternative if preferred.exists() else preferred


def stored_document_path(root, directory, record, area, name):
    """Durante migração interrompida, resolve cada arquivo no local já confirmado."""
    from .settings import AREAS
    metadata = record.get('documents',{}).get(f'{AREAS[area][1]}/{name}',{})
    if record.get('layout') == 'flat-v2' or metadata.get('path'):
        return flat_document_path(root,directory,record,area,name)
    legacy = inside(root,Path(directory)/AREAS[area][1]/name)
    if Path(directory).parent.name == '.execucoes':
        monthly = monthly_document_path(root,directory,area,name)
        if monthly.is_file() or record.get('layout') == 'monthly-by-system':
            return monthly
    return legacy


def migrate_documents(root, directory, record):
    """Checkpoint a verified copy before removing its previously indexed source."""
    from .documents import _final_name, publish_manual_archive
    from .settings import AREAS
    directory = inside(root,Path(directory))
    target_index = document_directory(root,record['id'],attribution=record['attribution'])
    for relative,metadata in record.get('documents',{}).items():
        area,name = metadata['area'],Path(relative).name
        if area not in AREAS or relative != f'{AREAS[area][1]}/{name}' or not _final_name(area,name):
            raise ValueError('Documento antigo não reconhecido.')
        source = stored_document_path(root,directory,record,area,name)
        stat=source.stat()
        if stat.st_size != metadata['size'] or stat.st_mtime_ns != metadata['mtime_ns']:
            raise ValueError('Documento antigo alterado após aprovação.')
        if metadata.get('sha256'):
            import hashlib
            if hashlib.sha256(source.read_bytes()).hexdigest() != metadata['sha256']:
                raise ValueError('Conteúdo do documento antigo alterado.')
        target = flat_document_path(root,target_index,record,area,name)
        if source != target:
            if target.exists():
                import hashlib
                if not source.exists() or hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(target.read_bytes()).digest():
                    raise ValueError('Conflito no documento de destino.')
            else:
                target.parent.mkdir(parents=True,exist_ok=True)
                temporary = inside(root, target.with_name('.'+target.name+'.'+UUID(record['id']).hex+'.staging'))
                try:
                    shutil.copy2(source, temporary)
                    import hashlib
                    if hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(temporary.read_bytes()).digest():
                        raise ValueError('Copia de migracao divergente da origem.')
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
        import hashlib
        stat=target.stat()
        metadata.update(path=target.relative_to(Path(root)).as_posix(),size=stat.st_size,mtime_ns=stat.st_mtime_ns,
                        sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
                        download_name=target.name if record['attribution']['trigger']=='monthly' else SYSTEM_NAMES[area]+target.suffix)
        write_manifest(root,directory,record)
        # A failed index update must leave the old location downloadable. Any
        # extra verified copy is retained rather than guessing that an index
        # replace failed before (rather than after) its durable update.
        if source != target:
            source.unlink()
            try:
                source.parent.rmdir()
                if source.parent.parent.name in LEGACY_MONTHLY_AREAS.values():
                    source.parent.parent.rmdir()
            except OSError:
                pass
    record['layout']='flat-v2'
    target_index.mkdir(parents=True,exist_ok=True)
    if record['attribution']['trigger']=='manual' and record.get('documents'):
        publish_manual_archive(root,record)
    write_manifest(root,target_index,record)
    if directory != target_index:
        (directory/'manifest.json').unlink()
        try:
            directory.rmdir()
            if directory.parent.name == '.execucoes':
                directory.parent.rmdir()
        except OSError:
            pass
    return target_index


def collection_home(root, identifier, attribution, created_at):
    from services import access_review_configuration_storage as configurations
    primary_config = configurations.enabled()
    if attribution is None and not primary_config:
        return Path(root)
    home = inside(root, Path(root)/'runtime/c'/UUID(str(identifier)).hex)
    if primary_config:
        configurations.export_execution(root,home,identifier)
    for name in ('config', 'modelos'):
        source = Path(root) / name
        for original in source.rglob('*') if source.is_dir() else []:
            inside(root, original)
            if original.is_file():
                if (primary_config and name=='config' and original.parent==source
                        and original.stem in configurations.SOURCES and original.suffix=='.json'):
                    continue
                target = inside(root, home / name / original.relative_to(source))
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, target)
    home.mkdir(parents=True, exist_ok=True)
    # Estado técnico de comparação não é uma evidência nem uma revisão arquivada.
    sources = [Path(root)/'runtime/inventarios-servidores', Path(root)/'dados/execucoes/ServidoresWindows/AD-V2']
    for source in reversed(sources):
        for original in source.glob('Inventario-Servidores-*.json'):
            if re.fullmatch(r'Inventario-Servidores-[A-Fa-f0-9]{64}\.json',original.name):
                inside(root,original)
                target = inside(root,home/'dados/execucoes/ServidoresWindows/AD-V2'/original.name)
                target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(original,target)
    return home


def sync_inventory(root, home):
    if Path(root) == Path(home):
        return
    for original in (Path(home)/'dados/execucoes/ServidoresWindows/AD-V2').glob('Inventario-Servidores-*.json'):
        if re.fullmatch(r'Inventario-Servidores-[A-Fa-f0-9]{64}\.json',original.name):
            inside(root,original)
            target = inside(root,Path(root)/'runtime/inventarios-servidores'/original.name)
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(original,target)


def execution_home(root, identifier):
    from .persistence import JobStore
    job = JobStore(root).get(identifier)
    relative = (job or {}).get('meta', {}).get('collection_home')
    return inside(root, Path(root) / relative) if relative else Path(root)
