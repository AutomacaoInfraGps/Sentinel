"""Read-only, sanitized inventory of six operational configuration files."""

from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import stat
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = ROOT / 'instance/access_review'
MAX_BYTES = 1024 * 1024
AREAS = frozenset({'windows', 'linux', 'admanager', 'firewalls'})
NUMBERS = {
    'tentativas': (1, 10), 'intervalo_segundos': (0, 300),
    'timeout_seconds': (60, 43200), 'retention_days': (1, 3650),
    'max_events': (10, 10000), 'automate_execution_timeout_seconds': (60, 43200),
    'automate_stop_grace_seconds': (5, 300),
}
WEB_FIELDS = {'browser_channel', 'verify_tls', 'allow_http', 'timeout_seconds', 'viewport'}
URLS = {'linux': ('zabbix_url', 'grafana_url'), 'admanager': ('admanager_url',),
        'firewalls': ('fortianalyzer_url', 'fortimanager_url'), 'sharepoint': ('site_url',)}
FIELDS = {
    'auditorias': set(NUMBERS) | {'areas', 'remover_prints_apos_validacao'},
    'linux': WEB_FIELDS | set(URLS['linux']),
    'admanager': WEB_FIELDS | set(URLS['admanager']),
    'firewalls': WEB_FIELDS | set(URLS['firewalls']) | {'fortianalyzer_adom', 'fortimanager_adom'},
    'notifications': {'sino_habilitado'},
    'sharepoint': {'enabled', 'site_url', 'folder_path'},
}
SECRET_KEYS = frozenset({'password', 'senha', 'secret', 'token', 'access_token',
                         'refresh_token', 'client_secret', 'api_key', 'authorization', 'private_key'})


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError()


def read_bytes(path):
    for current in (path, *path.parents):
        info = current.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)):
            raise ValueError()
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
        raise ValueError()
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    return raw


def tree_counts(value, depth=0, budget=None):
    budget = [10000] if budget is None else budget
    budget[0] -= 1
    if depth > 20 or budget[0] < 0:
        raise ValueError()
    result = Counter()
    if isinstance(value, dict):
        if set(value) == {'credential_ref'} and isinstance(value['credential_ref'], str):
            result['referencias_credenciais_declaradas'] += 1
        for key, item in value.items():
            if key.casefold() in SECRET_KEYS and item not in (None, '') and not (
                    isinstance(item, dict) and set(item) == {'credential_ref'}):
                result['campos_sigilosos_sem_referencia'] += 1
            result.update(tree_counts(item, depth+1, budget))
    elif isinstance(value, list):
        for item in value:
            result.update(tree_counts(item, depth+1, budget))
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError()
    return result


def url_summary(value):
    if value in (None, ''):
        return {'situacao': 'ausente'}
    if not isinstance(value, str):
        return {'situacao': 'invalida'}
    try:
        url = urlsplit(value)
        _ = url.port
        return {'situacao': 'preenchida', 'transporte': url.scheme if url.scheme in ('http', 'https') else 'outro',
                'host_presente': bool(url.hostname), 'usuario_ou_senha_embutidos': bool(url.username or url.password),
                'query_ou_fragmento_presente': bool(url.query or url.fragment)}
    except ValueError:
        return {'situacao': 'invalida'}


def summarize(name, value):
    if not isinstance(value, dict):
        raise ValueError()
    counters = tree_counts(value)
    report = {'campos_raiz': len(value), 'campos_raiz_desconhecidos': len(set(value) - FIELDS[name]),
              'referencias_credenciais_declaradas': counters['referencias_credenciais_declaradas'],
              'campos_sigilosos_sem_referencia': counters['campos_sigilosos_sem_referencia']}
    if name == 'auditorias':
        report['parametros_numericos'] = {
            key: ('ausente_usa_padrao' if key not in value else
                  'valido' if type(value[key]) is int and low <= value[key] <= high else 'invalido')
            for key, (low, high) in NUMBERS.items()}
        areas = value.get('areas')
        report['areas'] = {'situacao': 'padrao_do_codigo' if 'areas' not in value else
                          'lista' if isinstance(areas, list) else 'invalida',
                          'itens': len(areas) if isinstance(areas, list) else 0,
                          'itens_nao_reconhecidos': sum(not isinstance(item, str) or item not in AREAS
                                                      for item in areas) if isinstance(areas, list) else 0}
    report['indicadores'] = {key: ('ausente' if key not in value else value[key] if type(value[key]) is bool else 'invalido')
                            for key in ('enabled', 'sino_habilitado', 'verify_tls', 'allow_http', 'remover_prints_apos_validacao')
                            if key in FIELDS[name]}
    if name in URLS:
        report['enderecos'] = {field: url_summary(value.get(field)) for field in URLS[name]}
    report['validacao_funcional_completa'] = False
    return report


def audit(root=DATA_ROOT):
    sources = {}
    for name in FIELDS:
        path = Path(root) / 'config' / f'{name}.json'
        try:
            raw = read_bytes(path)
        except FileNotFoundError:
            sources[name] = {'presente': False}
            continue
        except (OSError, ValueError):
            sources[name] = {'presente': None, 'leitura_confirmada': False, 'diagnostico': 'fonte_nao_confirmada'}
            continue
        try:
            value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique, parse_constant=reject_constant)
            summary = summarize(name, value)
            stable = raw == read_bytes(path)
            sources[name] = {'presente': True, 'leitura_confirmada': True,
                             'segunda_leitura_confere': stable, **summary}
        except (OSError, ValueError, TypeError, RecursionError, OverflowError):
            sources[name] = {'presente': True, 'leitura_confirmada': False, 'diagnostico': 'estrutura_nao_confirmada'}
    return {'modo': 'levantamento_configuracoes_revisao_acessos_somente_leitura',
            'auditado_em_utc': datetime.now(timezone.utc).isoformat(),
            'auditoria_confirmada': all(source['presente'] is False or (source.get('leitura_confirmada') is True
                                       and source.get('segunda_leitura_confere') is True) for source in sources.values()),
            'fontes': sources, 'arquivos_ausentes_nao_comprovam_migracao': True,
            'snapshot_atomico_entre_fontes': False, 'ambiente_efetivo_web_pad_nao_comprovado': True,
            'configuracao_do_automate_vem_do_ambiente_nao_inspecionado': True,
            'varredura_de_campos_nao_prova_ausencia_de_segredos_em_texto': True,
            'pastas_credenciais_modelos_documentos_manifests_nao_lidas': True,
            'nomes_enderecos_contas_caminhos_e_segredos_exportados': False,
            'aplicativo_importado': False, 'postgresql_acessado': False, 'cofre_acessado': False,
            'jobs_executados': False, 'automate_acionado': False, 'arquivos_modificados': False,
            'backend_alterado': False}


def main():
    report = audit()
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report['auditoria_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
