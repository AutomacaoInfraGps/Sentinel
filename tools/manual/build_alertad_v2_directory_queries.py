"""Compile only the original directory and mailbox statements, never arbitrary SQL."""
import ast

from tools.manual.build_alertad_v2_effect_queries import SOURCE, ROOT, literal, normalize, compile_query

OUTPUT = ROOT / 'services/alertad_v2_directory_queries.py'


def queries():
    result = {'directory': set(), 'commands': set()}
    for filename, classes, default in (
        ('directory_tasks.py', {'DirectoryTasks', 'IntegratedDirectoryTasks'}, 'directory'),
        ('mailbox.py', {'CommandMailbox'}, 'commands'),
    ):
        module = ast.parse((SOURCE / filename).read_text(encoding='utf-8'))
        for cls in module.body:
            if not isinstance(cls, ast.ClassDef) or cls.name not in classes:
                continue
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef) or method.name in {'__init__', '_initialize', '_validate'}:
                    continue
                for call in ast.walk(method):
                    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or not call.args:
                        continue
                    if call.func.attr not in {'execute', 'executemany', '_one'}:
                        continue
                    receiver = ast.unparse(call.func.value)
                    # Mailbox.consume also executes two statements against tasks.
                    kind = 'directory' if receiver == 'tasks._connection' else default
                    if receiver not in {'self', 'self._connection', 'tasks._connection'}:
                        raise ValueError('unexpected database receiver')
                    sql = normalize(literal(call.args[0], {}))
                    if not sql.startswith(('SELECT ', 'INSERT ', 'UPDATE ', 'DELETE ')):
                        raise ValueError('unexpected directory statement')
                    result[kind].add(sql)
    return result


def generated():
    lines = ['"""Generated closed directory/mailbox statements; see build_alertad_v2_directory_queries.py."""', '']
    for kind, statements in queries().items():
        lines.append(kind.upper() + ' = {')
        for sql in sorted(statements):
            native, insert = compile_query(sql, kind)
            if sql in {'SELECT account FROM scope WHERE enabled=1', "SELECT * FROM jobs WHERE status='running'"}:
                native += ' ORDER BY source_order'
            if kind == 'commands' and ' ORDER BY created_at LIMIT 4' in native:
                native = native.replace(' ORDER BY created_at LIMIT 4', ' ORDER BY created_at,source_order LIMIT 4')
            lines.extend(('    ' + repr(sql) + ': (', '        ' + repr(native) + ',', '        ' + repr(insert) + '),'))
        lines.extend(('}', ''))
    return '\n'.join(lines)


if __name__ == '__main__':
    OUTPUT.write_text(generated(), encoding='utf-8', newline='\n')
    print('Closed directory/mailbox SQL catalogs generated.')
