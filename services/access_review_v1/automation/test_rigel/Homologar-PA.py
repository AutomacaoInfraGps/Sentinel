"""Prepara e confere o pacote do PA; não inicia coletas nem acessa SQL de produção."""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import sys


AREAS = ('linux', 'firewalls')
KEYS = tuple(prefix + suffix for prefix in
             ('ZABBIX', 'GRAFANA', 'FORTIANALYZER', 'FORTIMANAGER')
             for suffix in ('_USUARIO', '_SENHA'))
SQL_SELECTION = ('access-review-storage.json', 'access-review-sql-only.json',
                 'access-review-configuration-storage.json', 'access-review-configuration-sql-only.json')


def check_location(root, *, expected=Path('C:/testes')):
    root = Path(root).resolve()
    redirected = expected.exists() and bool(
        getattr(expected.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if redirected or root != expected.resolve():
        raise ValueError('HOMOLOGATION_PATH: extraia o pacote em C:\\testes.')
    if any(os.path.lexists(root / 'instance' / name) for name in SQL_SELECTION):
        raise ValueError('HOMOLOGATION_SQL: não copie seletores SQL de produção.')
    for name in ('instance', '.credentials'):
        path = root / name
        if path.exists() and (path.is_symlink() or not path.resolve().is_relative_to(root)):
            raise ValueError('HOMOLOGATION_PATH: diretório com redirecionamento.')
    for name in ('config', 'credentials', 'modelos', 'runtime', 'dados'):
        path = root / 'instance/access_review' / name
        if path.exists() and not path.resolve().is_relative_to(root):
            raise ValueError('HOMOLOGATION_PATH: diretório com redirecionamento.')
    return root


def prepare(root, production, *, source_store=None, target_store=None):
    """Lê somente configurações, modelos e referências web da identidade atual."""
    from core.secret_store import JsonSecretStore
    from services.access_review_v1.ad_vault import current_windows_sid, review_secret_store
    from services.access_review_v1.settings import MODELS
    root, production = Path(root).resolve(), Path(production).resolve()
    if root == production or root.is_relative_to(production) or production.is_relative_to(root):
        raise ValueError('HOMOLOGATION_PATH: pastas de teste e produção devem ser separadas.')
    # This standalone package deliberately has no production SQL credential.
    # Refuse stale legacy inputs once configuration authority moved to SQL.
    if any(os.path.lexists(production / 'instance' / name) for name in SQL_SELECTION[2:]):
        raise ValueError('HOMOLOGATION_CONFIG_SQL: configuracao de producao esta no SQL; '
                         'nao reutilizar JSONs antigos para preparar o pacote.')
    if any(os.path.lexists(root / 'instance' / name) for name in SQL_SELECTION):
        raise ValueError('HOMOLOGATION_SQL: nao copie seletores SQL de producao.')
    home = root / 'instance/access_review'
    source_home = production / 'instance/access_review'
    for name in ('config', 'credentials', 'modelos', 'runtime'):
        if not (home / name).resolve().is_relative_to(root):
            raise ValueError('HOMOLOGATION_PATH: diretório com redirecionamento.')
    configs = {}
    for area in AREAS:
        config = json.loads((source_home / 'config' / f'{area}.json').read_text(encoding='utf-8-sig'))
        if not isinstance(config, dict):
            raise ValueError('HOMOLOGATION_CONFIG: configuração inválida.')
        if config.get('verify_tls', True) is not True or config.get('allow_http', False) is not False:
            raise ValueError('HOMOLOGATION_HTTPS: o teste exige validação TLS e HTTPS.')
        model = source_home / 'modelos' / MODELS[area]
        if not model.is_file() or model.is_symlink():
            raise ValueError('HOMOLOGATION_MODEL: modelo necessário ausente ou redirecionado.')
        configs[area] = config
    manifest = json.loads((source_home / 'credentials/credentials.json').read_text(encoding='utf-8-sig'))
    refs = {}
    for key in KEYS:
        entry = manifest.get(key)
        if (not isinstance(entry, dict) or set(entry) != {'credential_ref'}
                or not isinstance(entry['credential_ref'], str)):
            raise ValueError('HOMOLOGATION_VAULT: manifesto web inválido.')
        refs[key] = entry['credential_ref']
    if source_store is None:
        scoped = production / '.credentials/access-review-web' / current_windows_sid() / 'secrets.json'
        source_store = JsonSecretStore(scoped if scoped.exists() else production / '.credentials/sentinel-secrets.json')
    values = source_store.get_many(list(refs.values()))
    if any(not isinstance(values.get(ref), str) or not values[ref] for ref in refs.values()):
        raise ValueError('HOMOLOGATION_VAULT: acesso web indisponível nesta identidade Windows.')
    # O cofre de destino é próprio do pacote e permanece cifrado por DPAPI CurrentUser.
    target_store = target_store or review_secret_store()
    if not Path(target_store.path).resolve().is_relative_to(root / '.credentials'):
        raise ValueError('HOMOLOGATION_VAULT: destino precisa pertencer ao pacote.')
    target_store.put_many({ref: values[ref] for ref in refs.values()})
    for name in ('config', 'modelos', 'credentials', 'runtime'):
        (home / name).mkdir(parents=True, exist_ok=True)
    for area, config in configs.items():
        (home / 'config' / f'{area}.json').write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
        shutil.copyfile(source_home / 'modelos' / MODELS[area], home / 'modelos' / MODELS[area])
    (home / 'credentials/credentials.json').write_text(
        json.dumps({key: {'credential_ref': ref} for key, ref in refs.items()}, indent=2), encoding='utf-8')
    (home / 'config/auditorias.json').write_text(json.dumps({
        'areas': list(AREAS), 'tentativas': 1, 'intervalo_segundos': 0,
        'timeout_seconds': 3600, 'remover_prints_apos_validacao': False,
    }, indent=2), encoding='utf-8')
    (home / 'config/sharepoint.json').write_text('{"enabled":false}', encoding='utf-8')
    (home / 'runtime/homologacao-pa.json').write_text(json.dumps({
        'areas': list(AREAS), 'production_database_used': False, 'sharepoint_enabled': False,
    }, indent=2), encoding='utf-8')
    return home


def check_ready(root):
    from services.access_review_v1.settings import configuration_issues
    home = root / 'instance/access_review'
    marker = json.loads((home / 'runtime/homologacao-pa.json').read_text(encoding='utf-8'))
    if marker != {'areas': list(AREAS), 'production_database_used': False, 'sharepoint_enabled': False}:
        raise ValueError('HOMOLOGATION_CONFIG: preparação não confirmada.')
    config = json.loads((home / 'config/auditorias.json').read_text(encoding='utf-8'))
    publication = json.loads((home / 'config/sharepoint.json').read_text(encoding='utf-8'))
    if config.get('areas') != list(AREAS) or publication != {'enabled': False}:
        raise ValueError('HOMOLOGATION_CONFIG: escopo ou publicação divergentes.')
    for area in AREAS:
        config = json.loads((home / 'config' / f'{area}.json').read_text(encoding='utf-8'))
        if config.get('verify_tls', True) is not True or config.get('allow_http', False) is not False:
            raise ValueError('HOMOLOGATION_HTTPS: configuração HTTPS divergente.')
    if configuration_issues(home, list(AREAS), 'completa'):
        raise ValueError('HOMOLOGATION_CONFIG: entradas necessárias ausentes ou inválidas.')
    sys.path.insert(0, str(root / 'services/access_review_v1/automation/src'))
    from access_review_credentials import load_credentials
    load_credentials(home / 'credentials/credentials.json', KEYS)
    return home


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'check'))
    args = parser.parse_args()
    try:
        root = check_location(Path(__file__).resolve().parent)
        from services.access_review_v1.rigel_test import verify_package
        verify_package(root)
        if args.action == 'prepare':
            home = prepare(root, Path('C:/Automacao'))
            print('PREPARACAO_OK: configurações e modelos copiados; quatro acessos web no cofre separado.')
        else:
            home = check_ready(root)
            print('HOMOLOGACAO_OK: Linux e Firewalls; banco local isolado; publicação desabilitada.')
        print('RESULTADOS:', home)
        return 0
    except Exception as exc:
        # Mensagens de bibliotecas e cofres podem conter detalhes sensíveis.
        print('HOMOLOGATION_SETUP_FAILED | Tipo:', type(exc).__name__)
        if isinstance(exc, ValueError) and str(exc).startswith('HOMOLOGATION_'):
            print(str(exc))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
