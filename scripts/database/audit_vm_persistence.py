"""Inventory VM persistence in source code only; never import the application."""

import argparse
import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_FILES = ('web_config.py', 'vm_manager.py', 'gerenciar_vms.py', 'executar_tudo.py')


def _owned(node):
    """Walk a scope without counting its nested functions/classes twice."""
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from _owned(child)


def _bindings(node):
    result = {}
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        args = [*node.args.posonlyargs, *node.args.args]
        for argument, value in zip(args[-len(node.args.defaults):], node.args.defaults):
            result.setdefault(argument.arg, []).append(value)
    for item in _owned(node):
        if isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    result.setdefault(target.id, []).append(item.value)
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.value is not None:
            result.setdefault(item.target.id, []).append(item.value)
    return result


def _is_vm_path(node, bindings, attributes, visited=frozenset()):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.replace('\\', '/').rsplit('/', 1)[-1] == 'vms.json'
    if isinstance(node, ast.Name) and node.id not in visited:
        return any(_is_vm_path(value, bindings, attributes, visited | {node.id})
                   for value in bindings.get(node.id, []))
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'self':
        key = 'self.' + node.attr
        return key not in visited and any(_is_vm_path(value, bindings, attributes, visited | {key})
                                          for value in attributes.get(node.attr, []))
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
        return any(_is_vm_path(value, bindings, attributes, visited) for value in (node.left, node.right))
    if isinstance(node, ast.Call):
        function = ast.unparse(node.func)
        if function in ('Path', 'pathlib.Path', 'os.path.join', 'str'):
            return any(_is_vm_path(value, bindings, attributes, visited) for value in node.args)
    return False


def _scopes(tree):
    yield '<modulo>', tree, {}, {}

    def functions(body, prefix='', defaults=None, attributes=None):
        for node in body:
            if isinstance(node, ast.ClassDef):
                constructor = next((item for item in node.body if isinstance(item, ast.FunctionDef)
                                    and item.name == '__init__'), None)
                class_defaults = _bindings(constructor) if constructor else {}
                class_attributes = {}
                if constructor:
                    for item in _owned(constructor):
                        if isinstance(item, ast.Assign):
                            for target in item.targets:
                                if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                                        and target.value.id == 'self'):
                                    class_attributes.setdefault(target.attr, []).append(item.value)
                yield from functions(node.body, prefix + node.name + '.', class_defaults, class_attributes)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield prefix + node.name, node, defaults or {}, attributes or {}
                yield from functions(node.body, prefix + node.name + '.', defaults, attributes)

    yield from functions(tree.body)


def analyze_source(raw, filename):
    tree = ast.parse(raw.decode('utf-8-sig'))
    reads, writes, uncertain = [], [], []
    graph = {}
    for name, scope, defaults, attributes in _scopes(tree):
        bindings = {**defaults, **_bindings(scope)}
        calls = [node for node in _owned(scope) if isinstance(node, ast.Call)]
        graph[name] = set()
        for call in calls:
            if isinstance(call.func, ast.Name):
                graph[name].add(call.func.id)
            elif (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                  and call.func.value.id == 'self' and '.' in name):
                graph[name].add(name.rsplit('.', 1)[0] + '.' + call.func.attr)
            target, mode = None, None
            if isinstance(call.func, ast.Name) and call.func.id == 'open' and call.args:
                target = call.args[0]
                mode = call.args[1] if len(call.args) > 1 else ast.Constant('r')
            elif isinstance(call.func, ast.Attribute) and call.func.attr in ('open', 'write_text', 'write_bytes'):
                target = call.func.value
                mode = (call.args[0] if call.args else ast.Constant('r')) if call.func.attr == 'open' else ast.Constant('w')
            if target is None or not _is_vm_path(target, bindings, attributes):
                continue
            for keyword in call.keywords:
                if keyword.arg == 'mode':
                    mode = keyword.value
            entry = {'funcao': name, 'linha': call.lineno}
            if not isinstance(mode, ast.Constant) or not isinstance(mode.value, str):
                uncertain.append(entry)
            elif any(character in mode.value for character in 'wax+'):
                writes.append(entry)
            else:
                reads.append(entry)
    direct = {item['funcao'] for item in writes}
    dependent = set(direct)
    while True:
        expanded = dependent | {name for name, calls in graph.items() if calls & dependent}
        if expanded == dependent:
            break
        dependent = expanded
    return {'arquivo_codigo': filename, 'sha256_codigo': hashlib.sha256(raw).hexdigest(),
            'leituras_arquivo': reads, 'gravacoes_arquivo': writes, 'aberturas_modo_indeterminado': uncertain,
            'chamadores_transitivos_de_gravacao': sorted(dependent - direct)}


def audit(root=ROOT):
    files = []
    for name in SOURCE_FILES:
        try:
            files.append(analyze_source((Path(root) / name).read_bytes(), name))
        except (OSError, ValueError, SyntaxError, UnicodeError):
            files.append({'arquivo_codigo': name, 'diagnostico': 'codigo_ausente_ou_invalido'})
    return {'modo': 'auditoria_estatica_persistencia_vms', 'arquivos': files,
            'arquivos_de_codigo_validos': sum('diagnostico' not in item for item in files),
            'pontos_de_gravacao_json': sum(len(item.get('gravacoes_arquivo', [])) for item in files),
            'aplicativo_importado': False, 'cadastro_json_lido': False, 'postgresql_acessado': False,
            'cofre_acessado': False, 'equipamentos_consultados': False, 'arquivos_modificados': False,
            'identidades_ips_e_credenciais_exportados': False,
            'caminhos_dinamicos_e_chamadas_indiretas_nao_totalmente_resolvidos': True,
            'fluxo_de_execucao_e_alcancabilidade_nao_comprovados': True,
            'parametros_podem_alterar_caminhos_padrao': True,
            'migracao_sql_exclusiva_de_vms_nao_afirmada': True}


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = audit()
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report['arquivos_de_codigo_validos'] == len(SOURCE_FILES) else 1


if __name__ == '__main__':
    raise SystemExit(main())
