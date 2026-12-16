"""Map known regional/server write boundaries by parsing source, never runtime data."""

import argparse
import ast
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = {
    'gerenciar_regionais.py': {
        'GerenciadorRegionais.salvar_regionais': (
            'json.dump', 'os.replace', 'enqueue_server_snapshot', 'publish_link_catalog'),
        'GerenciadorRegionais.adicionar_servidor': ('self.salvar_regionais',),
        'GerenciadorRegionais.atualizar_servidor': ('self.salvar_regionais',),
        'GerenciadorRegionais.remover_servidor': ('self.salvar_regionais',),
        'GerenciadorRegionais.adicionar_regional': ('self.salvar_regionais',),
        'GerenciadorRegionais.editar_regional': ('self.salvar_regionais',),
        'GerenciadorRegionais.atualizar_regional': ('self.salvar_regionais',),
        'GerenciadorRegionais.remover_regional': ('self.salvar_regionais',),
        'GerenciadorRegionais.atualizar_link': ('self.salvar_regionais',),
        'GerenciadorRegionais.adicionar_link': ('self.salvar_regionais',),
        'GerenciadorRegionais.remover_link': ('self.salvar_regionais',),
        'GerenciadorRegionais.recarregar_regionais': ('self._carregar_regionais',),
    },
    'gerenciar_servidores.py': {
        'GerenciadorServidores._salvar_servidores': ('json.dump', 'os.replace'),
        'GerenciadorServidores.adicionar_servidor': ('self._salvar_servidores',),
        'GerenciadorServidores.editar_servidor': ('self._salvar_servidores',),
        'GerenciadorServidores.remover_servidor': ('self._salvar_servidores',),
        'GerenciadorServidores.importar_configuracao': ('self._salvar_servidores',),
        'GerenciadorServidores._migrar_do_formato_antigo': ('self._salvar_servidores',),
    },
    'web_config.py': {
        'api_salvar_servidor_regional': (
            'gerenciador_regionais.atualizar_servidor',
            'gerenciador_regionais.adicionar_servidor'),
        '_persistir_links_internet_exibicao': ('gerenciador_regionais.salvar_regionais',),
        '_persistir_links_internet_exibicao_lote': ('gerenciador_regionais.salvar_regionais',),
        '_atualizar_link_internet_exibicao': ('gerenciador_regionais.salvar_regionais',),
        '_carregar_links_cadastrados_fortigate': ('source_available', 'read_structure'),
        '_carregar_indice_regionais_vpn': ('source_available', 'read_structure'),
    },
    'executar_tudo.py': {
        '_carregar_servidores_da_estrutura': ('GerenciadorRegionais',),
        '_carregar_indice_regionais': ('source_available', 'read_structure'),
        '_carregar_links_cadastrados_fortigate': ('source_available', 'read_structure'),
        '_carregar_servidores_configurados': ('enabled', '_carregar_servidores_da_estrutura'),
        '_contar_total_regionais_cadastradas': ('source_available', 'read_structure'),
    },
}
WRITE_CALLS = frozenset({'self.salvar_regionais', 'self._salvar_servidores',
                         'gerenciador_regionais.salvar_regionais'})


def _definitions(body, prefix=''):
    for node in body:
        if isinstance(node, ast.ClassDef):
            yield from _definitions(node.body, prefix + node.name + '.')
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node


def _calls(node):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(child, ast.Call):
            yield child
        yield from _calls(child)


def analyze_source(raw, contracts):
    definitions = dict(_definitions(ast.parse(raw.decode('utf-8-sig')).body))
    results = []
    for name, expected in contracts.items():
        node = definitions.get(name)
        calls = list(_calls(node)) if node is not None else []
        found = {ast.unparse(call.func) for call in calls}
        missing = sorted(set(expected) - found)
        results.append({
            'funcao': name, 'linha': node.lineno if node is not None else None,
            'definicao_presente': node is not None,
            'chamadas_esperadas_presentes': sorted(set(expected) & found),
            'chamadas_esperadas_ausentes': missing,
            'contrato_localizado': node is not None and not missing,
        })
    return results


def unmapped_writes(raw, contracts):
    tree = ast.parse(raw.decode('utf-8-sig'))
    covered = set()
    for name, node in _definitions(tree.body):
        for call in _calls(node):
            target = ast.unparse(call.func)
            if target in contracts.get(name, ()):
                covered.add((call.lineno, call.col_offset))
    # Include nested functions and module-level calls; never print their arguments.
    return sorted([{'linha': node.lineno, 'chamada': ast.unparse(node.func)}
            for node in ast.walk(tree) if isinstance(node, ast.Call)
            and ast.unparse(node.func) in WRITE_CALLS
            and (node.lineno, node.col_offset) not in covered], key=lambda item: item['linha'])


def audit(root=ROOT):
    files = []
    for filename, contracts in CONTRACTS.items():
        try:
            raw = (Path(root) / filename).read_bytes()
            boundaries = analyze_source(raw, contracts)
            unmapped = unmapped_writes(raw, contracts)
            files.append({'arquivo_codigo': filename, 'pontos_conhecidos': boundaries,
                          'gravacoes_conhecidas_fora_do_mapa': unmapped,
                          'contratos_localizados': not unmapped and all(
                              x['contrato_localizado'] for x in boundaries)})
        except (OSError, SyntaxError, UnicodeError, ValueError, RecursionError):
            files.append({'arquivo_codigo': filename, 'contratos_localizados': False,
                          'diagnostico': 'codigo_ausente_ou_invalido'})
    return {
        'modo': 'mapeamento_estatico_escrita_regionais_e_servidores',
        'arquivos': files,
        'todos_contratos_localizados': all(x['contratos_localizados'] for x in files),
        'escopo': 'pontos_conhecidos_no_codigo_nao_inventario_completo_de_escritores',
        'chamadas_detectadas_nao_comprovam_execucao_ou_commit': True,
        'aliases_e_chamadas_dinamicas_nao_resolvidos': True,
        'busca_limitada_a_arquivos_e_chamadas_declarados': True,
        'aplicativo_importado': False, 'cadastros_operacionais_lidos': False,
        'postgresql_acessado': False, 'cofre_acessado': False,
        'equipamentos_consultados': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
        'backend_alterado': False, 'migracao_sql_exclusiva_nao_afirmada': True,
    }


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = audit()
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report['todos_contratos_localizados'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
