"""Generate a closed SQL query catalog for the unchanged integrated effects rules."""
import ast
from pathlib import Path
import re

from services.alertad_v2_schema import STORES

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / 'services/alertad_v2_effect_queries.py'
SOURCE = ROOT / 'services/alertad_v2/src/alertad_v2'


def normalize(sql):
    return ' '.join(sql.split())


def literal(node, values):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and node.id in values:
        return values[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return literal(node.left, values) + literal(node.right, values)
    raise ValueError('not a closed SQL expression')


def queries():
    result = set()
    for filename, classname in (('detection.py', 'EffectStore'), ('integrated.py', 'IntegratedEffects')):
        module = ast.parse((SOURCE / filename).read_text(encoding='utf-8'))
        cls = next(item for item in module.body if isinstance(item, ast.ClassDef) and item.name == classname)
        for method in cls.body:
            if not isinstance(method, ast.FunctionDef) or method.name in {'_initialize', '_validate', '__init__'}:
                continue
            for call in ast.walk(method):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or not call.args:
                    continue
                if call.func.attr not in {'execute', 'executemany', '_one'}:
                    continue
                for column in ('successes_total', 'failures_total'):
                    sql = normalize(literal(call.args[0], {'column': column}))
                    if not sql.startswith(('SELECT ', 'INSERT ', 'UPDATE ', 'DELETE ')):
                        raise ValueError('unexpected effects statement')
                    result.add(sql)
    return result


def compile_query(sql, store='effects'):
    if store not in {'effects', 'directory', 'commands'}:
        raise ValueError('unrecognized store')
    tables = STORES[store]['tables']
    native = sql
    insert = re.match(r'INSERT( OR IGNORE)? INTO (\w+)(?:\s*\(([^)]+)\))? VALUES\s*\((.*?)\)(.*)$', sql)
    kind = None
    if insert:
        ignored, kind, columns, values, suffix = insert.groups()
        if kind not in tables:
            raise ValueError('unrecognized insert target')
        names = [column[0] for column in tables[kind]['columns']]
        columns = [value.strip() for value in columns.split(',')] if columns else names
        if any(column not in names for column in columns):
            raise ValueError('unrecognized insert field')
        if ignored:
            if suffix:
                raise ValueError('ambiguous ignore/upsert')
            primary = [name for position, name in sorted((column[4], column[0]) for column in tables[kind]['columns'] if column[4])]
            if not primary:
                raise ValueError('ignore requires an explicit business identity')
            suffix = ' ON CONFLICT(' + ','.join(primary) + ') DO NOTHING'
        if ' DO UPDATE SET ' in suffix:
            prefix, updates = suffix.split(' DO UPDATE SET ', 1)
            updates = updates.replace(kind + '.', 'current_row.')
            for column in names:
                updates = re.sub(r'(?<![\w.])' + re.escape(column) + r'(?!\w|\s*=)', 'current_row.' + column, updates)
            suffix = prefix + ' DO UPDATE SET ' + updates
        native = ('INSERT INTO operacional.alertad_v2_' + store + '_' + kind + ' AS current_row (source_order,' +
                  ','.join(columns) + ') VALUES (?,' + values + ')' + suffix)
    else:
        if sql.startswith('INSERT '):
            raise ValueError('unrecognized insert grammar')
        for name in tables:
            native = re.sub(r'\b' + re.escape(name) + r'\b', 'operacional.alertad_v2_' + store + '_' + name, native)
        native = re.sub(r'\browid\b', 'source_order', native)
    return native.replace('?', '%s'), kind


def generated():
    catalog = {sql: compile_query(sql) for sql in sorted(queries())}
    lines = ['"""Generated closed effects statements; regenerate with build_alertad_v2_effect_queries.py."""', '', 'QUERIES = {']
    for sql, (native, kind) in catalog.items():
        lines.extend(('    ' + repr(sql) + ': (', '        ' + repr(native) + ',', '        ' + repr(kind) + '),'))
    return '\n'.join([*lines, '}', ''])


if __name__ == '__main__':
    OUTPUT.write_text(generated(), encoding='utf-8', newline='\n')
    print('Closed effects SQL catalog generated.')
