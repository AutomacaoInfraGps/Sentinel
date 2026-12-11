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
MONTHLY_AREAS = {'windows':'Revisão Windows','linux':'Revisão Linux',
                 'admanager':'Revisão ADManager','firewalls':'Revisão Firewalls'}


def inside(root, path):
    root, path = Path(root).resolve(), Path(path)
    if path.is_symlink() or path.resolve() == root or not path.resolve().is_relative_to(root):
        raise ValueError('Diretório fora da instância de revisão.')
    return path


def document_base(root):
    return inside(root, Path(root) / 'dados/documentos')


def manifests(root):
    base = document_base(root)
    for pattern in ('*/manifest.json', 'RevisoesManuais/*/manifest.json', '[0-9][0-9][0-9][0-9]/*/manifest.json',
                    '[0-9][0-9][0-9][0-9]/*/.execucoes/*/manifest.json'):
        for path in base.glob(pattern):
            try:
                inside(root, path)
                if path.parent.name == str(UUID(path.parent.name)):
                    yield path
            except ValueError:
                continue


def document_directory(root, identifier, *, attribution=None, created_at=None):
    identifier = str(UUID(str(identifier)))
    base = document_base(root)
    if attribution is not None:
        context = validate_attribution(attribution)
        if context['trigger'] == 'manual':
            return inside(root, base / 'RevisoesManuais' / identifier)
        date = datetime.fromtimestamp(created_at if created_at is not None else datetime.now().timestamp(), timezone.utc)
        local = date.astimezone(ZoneInfo('America/Sao_Paulo'))
        return inside(root, base / str(local.year) / MONTHS[local.month-1] / '.execucoes' / identifier)
    # Índice não é derivado de parâmetros do cliente; procura somente as estruturas permitidas.
    choices = [base / 'RevisoesManuais' / identifier, base / identifier]
    choices += [month/'.execucoes'/identifier for year in base.glob('[0-9][0-9][0-9][0-9]')
                for month in year.iterdir() if month.name in MONTHS and month.is_dir()]
    choices += [year / identifier for year in base.glob('[0-9][0-9][0-9][0-9]') if year.is_dir()]
    for choice in choices:
        inside(root, choice)
        if (choice / 'manifest.json').is_file():
            return choice
    return inside(root, base / identifier)  # Compatibilidade para entradas antigas sem autoria.


def monthly_document_path(root, directory, area, name):
    """Arquivo mensal: ano/mês/sistema/ID/arquivo; índice fica separado dos sistemas."""
    directory = inside(root,directory)
    if directory.parent.name != '.execucoes' or directory.parent.parent.name not in MONTHS:
        raise ValueError('Índice mensal inválido.')
    return inside(root,directory.parents[1]/MONTHLY_AREAS[area]/directory.name/name)


def stored_document_path(root, directory, record, area, name):
    """Durante migração interrompida, resolve cada arquivo no local já confirmado."""
    from .settings import AREAS
    legacy = inside(root,Path(directory)/AREAS[area][1]/name)
    if Path(directory).parent.name == '.execucoes':
        monthly = monthly_document_path(root,directory,area,name)
        if monthly.is_file() or record.get('layout') == 'monthly-by-system':
            return monthly
    return legacy


def organize_monthly(root, directory, record):
    """Migra arquivos antigos para o sistema do mês, sem sobrescrever outras revisões."""
    from .documents import _final_name
    from .settings import AREAS
    for relative,metadata in record.get('documents',{}).items():
        area, name = metadata['area'], Path(relative).name
        if area not in AREAS or relative != f'{AREAS[area][1]}/{name}' or not _final_name(area,name):
            raise ValueError('Registro mensal inválido.')
        source = inside(root,Path(directory)/relative)
        target = monthly_document_path(root,directory,area,name)
        if target.exists():
            stat = target.stat()
            if stat.st_size != metadata['size'] or stat.st_mtime_ns != metadata['mtime_ns']:
                raise ValueError('Arquivo mensal de destino divergente.')
            if source.exists():
                import hashlib
                if hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(target.read_bytes()).digest():
                    raise ValueError('Conflito no arquivo mensal.')
                source.unlink()
        elif source.is_file():
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.move(str(source),str(target))
        else:
            raise FileNotFoundError('Documento mensal ausente.')
        try:
            source.parent.rmdir()
        except OSError:
            pass
    record['layout'] = 'monthly-by-system'


def collection_home(root, identifier, attribution, created_at):
    if attribution is None:
        return Path(root)
    home = inside(root, document_directory(root, identifier, attribution=attribution, created_at=created_at) / '_coleta')
    for name in ('config', 'modelos'):
        source = Path(root) / name
        for original in source.rglob('*') if source.is_dir() else []:
            inside(root, original)
            if original.is_file():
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
