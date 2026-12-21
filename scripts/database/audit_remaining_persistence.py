"""Find persistence candidates in tracked application source without importing the application."""

import ast
from collections import Counter, defaultdict
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import warnings

ROOT = Path(__file__).resolve().parents[2]
FAMILIES = (
    ('firmware_agendamentos_e_historico', 'services/switch_update_v01/'),
    ('revisao_acessos', 'services/access_review_v1/'),
    ('alertad_v1', 'services/alertad_v1/'),
    ('alertad_v2', 'services/alertad_v2/'),
    ('manutencao_ad', 'services/ad_maintenance/'),
    ('replicacao_diagnosticos', 'services/replication_'),
    ('replicacao_diagnosticos', 'scripts/replicacao/'),
    ('sofia', 'sofia/'),
    ('permissoes_regionais', 'regional_access.py'),
    ('credenciais_dpapi_excecao_autorizada', 'core/secret_store.py'),
)


def selected(path):
    p = PurePosixPath(path)
    if p.is_absolute() or '..' in p.parts:
        return False
    if p.suffix not in ('.py', '.js'):
        return False
    if any(part in ('tests', 'test', 'tools', 'node_modules', 'instance', 'output', 'data', 'docs',
                    'database', 'ambientes', '__pycache__') or part.startswith('.') for part in p.parts):
        return False
    if p.name.startswith(('test_', 'Testar-')) or p.stem.endswith('_test'):
        return False
    return True


def family(path):
    return next((label for label, prefix in FAMILIES if path.startswith(prefix)), 'demais_modulos_a_classificar')


def analyze_python(source):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        tree = ast.parse(source)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                aliases[name.asname or name.name] = name.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for name in node.names:
                aliases[name.asname or name.name] = node.module + '.' + name.name
    counts = Counter()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        first, _, rest = name.partition('.')
        canonical = aliases.get(first, first) + ('.' + rest if rest else '')
        if canonical == 'sqlite3.connect':
            counts['sqlite'] += 1
        elif canonical == 'json.dump':
            counts['json_gravado'] += 1
        elif name.endswith('.write_text'):
            counts['arquivo_texto_gravado'] += 1
        elif name.endswith('.write_bytes'):
            counts['arquivo_binario_gravado'] += 1
        elif name == 'open' or name.endswith('.open'):
            index = 1 if name == 'open' else 0
            mode = next((kw.value for kw in node.keywords if kw.arg == 'mode'),
                        node.args[index] if len(node.args) > index else None)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) and any(char in mode.value for char in 'wax+'):
                counts['arquivo_aberto_para_escrita'] += 1
    return dict(counts)


def audit_code(root=ROOT, *, files=None):
    root = Path(root)
    result = {'modo': 'levantamento_codigo_persistencias_candidatas_somente_leitura',
              'auditoria_confirmada': False, 'aplicativo_importado': False,
              'arquivos_de_dados_abertos': False, 'postgresql_acessado': False,
              'arquivos_modificados': False, 'credenciais_acessadas': False,
              'ocorrencia_no_codigo_nao_prova_uso_ativo': True,
              'ausencia_de_ocorrencias_nao_prova_migracao_integral': True,
              'caches_logs_e_artefatos_exigem_classificacao': True}
    result['fontes_powershell_nao_examinadas'] = True
    try:
        if files is None:
            listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--', '*.py', '*.js'],
                                    capture_output=True, check=True, timeout=15)
            files = listed.stdout.decode('utf-8').rstrip('\0').split('\0')
        groups = defaultdict(lambda: {'arquivos_codigo': [], 'ocorrencias_por_tipo': Counter()})
        examined = errors = 0
        for name in sorted(set(files)):
            if not selected(name):
                continue
            path = root.joinpath(*PurePosixPath(name).parts)
            # Never follow source links outside the checkout.
            if not path.resolve().is_relative_to(root.resolve()):
                errors += 1
                continue
            try:
                if path.stat().st_size > 2_000_000:
                    raise ValueError()
                source = path.read_text(encoding='utf-8-sig')
                counts = analyze_python(source) if path.suffix == '.py' else {
                    'armazenamento_navegador': len(re.findall(r'\b(?:localStorage|sessionStorage)\.setItem\s*\(', source))}
                counts = {key: value for key, value in counts.items() if value}
                examined += 1
                if counts:
                    target = groups[family(name)]
                    target['arquivos_codigo'].append(name)
                    target['ocorrencias_por_tipo'].update(counts)
            except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
                errors += 1
        result.update(auditoria_confirmada=errors == 0, arquivos_codigo_examinados=examined,
                      arquivos_nao_examinados=errors,
                      familias={key: {**value, 'ocorrencias_por_tipo': dict(value['ocorrencias_por_tipo'])}
                                for key, value in sorted(groups.items())})
    except (OSError, UnicodeError, subprocess.SubprocessError):
        result['diagnostico'] = 'levantamento_nao_confirmado'
    return result


def main():
    report = audit_code()
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report['auditoria_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
