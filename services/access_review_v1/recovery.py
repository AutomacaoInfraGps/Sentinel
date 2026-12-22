"""Evidencias de recuperacao isoladas e vinculadas a uma execucao."""
import hashlib
import json
import re
from pathlib import Path
import shutil
from uuid import UUID
from .settings import AREAS, MODELS, DATA_ROOT, _remount_diagnostics


def _base(root, execution_id, area, *, new=False):
    if area not in AREAS:
        raise ValueError('Área inválida.')
    root = Path(root).resolve()
    identifier=UUID(str(execution_id))
    legacy=root/'dados/recuperacao'/str(identifier)/area
    path = root/'runtime/e'/identifier.hex/{'windows':'w','linux':'l','admanager':'a','firewalls':'f'}[area]
    if not new and not (path/'manifest.json').is_file() and (legacy/'manifest.json').is_file():
        path=legacy
    if not path.resolve().is_relative_to(root):
        raise ValueError('Diretório de recuperação inválido.')
    return path


def _home(base):
    return base/'home' if (base/'home').is_dir() else base/'h'


def _allowed_relative(relative, area):
    if area == 'windows' and re.fullmatch(
            r'dados/execucoes/ServidoresWindows/(?:Resultado-AD-V2\.json|AD-V2/[A-Za-z0-9-]+/(?:Coleta-Piloto\.json|evidencias/[A-Za-z0-9_.-]+\.png))', relative):
        return True
    folder = AREAS[area][1]
    path = Path(relative)
    fixed = {'config/auditorias.json', f'modelos/{MODELS[area]}',
             'dados/execucoes/Inventario-Evidencias-ServidoresWindows.json',
             f'dados/execucoes/{folder}/Coleta-ServidoresWindows.json',
             'dados/execucoes/ServidoresWindows/Usuarios AD - Ativos.xlsx',
             f'dados/execucoes/{folder}/Dados-AuditoriaLinux.json',
             f'dados/execucoes/{folder}/Resultado-AuditoriaADManager.json',
             f'dados/execucoes/{folder}/Resultado-AuditoriaFirewalls.json'}
    return relative in fixed or (path.parent.as_posix() == f'dados/evidencias/{folder}' and path.suffix == '.png')


def preserve_evidence(root, execution_id, area, *, source_root=None):
    root = Path(root).resolve()
    source_root=Path(source_root or root).resolve()
    if source_root != root and not source_root.is_relative_to(root):
        raise ValueError('Origem de recuperação fora da instância.')
    if _remount_diagnostics(source_root, area):
        raise ValueError('A coleta não possui todas as evidências obrigatórias.')
    base = _base(root, execution_id, area,new=True)
    home = base / 'h'
    folder = AREAS[area][1]
    files = [source_root / 'config' / 'auditorias.json', source_root / 'modelos' / MODELS[area]]
    files += list((source_root / 'dados' / 'evidencias' / folder).glob('*.png'))
    extras = {
        'windows': ['dados/execucoes/Inventario-Evidencias-ServidoresWindows.json',
                    'dados/execucoes/ServidoresWindows/Coleta-ServidoresWindows.json',
                    'dados/execucoes/ServidoresWindows/Usuarios AD - Ativos.xlsx'],
        'linux': ['dados/execucoes/Linux/Dados-AuditoriaLinux.json'],
        'admanager': ['dados/execucoes/ADManager/Resultado-AuditoriaADManager.json'],
        'firewalls': ['dados/execucoes/Firewalls/Resultado-AuditoriaFirewalls.json'],
    }
    files += [source_root / name for name in extras.get(area, []) if (source_root / name).is_file()]
    if area == 'windows' and (source_root / 'dados/execucoes/ServidoresWindows/Resultado-AD-V2.json').is_file():
        from .ad_v2 import evidence_files
        files = evidence_files(source_root)
    records = {}
    for source in files:
        if source.is_symlink() or not source.resolve().is_relative_to(source_root):
            raise ValueError('Evidência fora da instância.')
        relative = source.relative_to(source_root)
        target = home / relative
        if not target.resolve().is_relative_to(base.resolve()):
            raise ValueError('Destino de recuperação inválido.')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        records[relative.as_posix()] = {'size': target.stat().st_size,
                                      'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
    base.mkdir(parents=True, exist_ok=True)
    (base / 'manifest.json').write_text(json.dumps(records), encoding='utf-8')


def recovery_available(root, execution_id, area, *, verify_hash=False):
    try:
        base = _base(root, execution_id, area)
        files = json.loads((base / 'manifest.json').read_text(encoding='utf-8'))
        if not files:
            return False
        for relative, record in files.items():
            if not _allowed_relative(relative, area):
                return False
            path = _home(base) / relative
            if path.is_symlink() or not path.resolve().is_relative_to(_home(base).resolve()):
                return False
            if path.stat().st_size != record['size']:
                return False
            if verify_hash and hashlib.sha256(path.read_bytes()).hexdigest() != record['sha256']:
                return False
        return not _remount_diagnostics(_home(base), area)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def prepare_recovery(root, source_id, area, new_id):
    if not recovery_available(root, source_id, area, verify_hash=True):
        raise ValueError('As evidências desta execução estão incompletas ou foram alteradas.')
    source = _home(_base(root, source_id, area))
    target = Path(root)/'runtime/g'/UUID(str(new_id)).hex/{'windows':'w','linux':'l','admanager':'a','firewalls':'f'}[area]
    if not target.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('Destino inválido.')
    records = json.loads((_base(root, source_id, area) / 'manifest.json').read_text(encoding='utf-8'))
    for relative in records:
        destination = target / relative
        if not destination.resolve().is_relative_to(target.resolve()):
            raise ValueError('Destino inválido.')
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, destination)
    return target


def clear_recovery_pngs(root, execution_id, area):
    if area == 'windows':
        home = _home(_base(root, execution_id, area))
        if (home / 'dados/execucoes/ServidoresWindows/Resultado-AD-V2.json').is_file():
            from .ad_v2 import evidence_files
            for path in evidence_files(home):
                if path.suffix == '.png':
                    path.unlink()
            return
    evidence = _home(_base(root, execution_id, area)) / 'dados' / 'evidencias' / AREAS[area][1]
    if not evidence.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('Diretório inválido.')
    for path in evidence.glob('*.png'):
        if not path.is_symlink() and path.resolve().is_relative_to(evidence.resolve()):
            path.unlink()
