"""Generate the closed readonly catalog used by the unchanged panel renderer."""
import ast

from tools.manual.build_alertad_v2_effect_queries import SOURCE, ROOT, literal, normalize, compile_query

OUTPUT = ROOT / 'services/alertad_v2_projection_queries.py'
AGGREGATES = {'SELECT account_id,kind,occurred_at FROM alerts WHERE occurred_at>=?',
              "SELECT * FROM notices WHERE channel='teams' AND kind IN ('password_expired','password_expired_summary') AND day>=?"}


def generated():
    module = ast.parse((SOURCE / 'web_projection.py').read_text(encoding='utf-8'))
    statements = {}
    for method in module.body:
        if not isinstance(method, ast.FunctionDef) or method.name not in {'build_projection', 'account_details'}:
            continue
        for call in ast.walk(method):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or not call.args:
                continue
            if ast.unparse(call.func) != 'connection.execute':
                continue
            sql = normalize(literal(call.args[0], {}))
            if sql in AGGREGATES or sql == 'PRAGMA user_version':
                continue
            if not sql.startswith('SELECT '):
                raise ValueError('readonly renderer required')
            kind = 'directory' if any('FROM ' + name in sql for name in ('passwords', 'lockouts', 'jobs', 'notices', 'query_audit')) else 'effects'
            native, insert = compile_query(sql, kind)
            # The renderer only consumes states for the active scope. Historical
            # accounts must not grow the current panel read beyond its 10k scope.
            state_tables = {'accounts': 'account_id', 'passwords': 'account', 'lockouts': 'account',
                            'latest_activity': 'account_id', 'daily_counts': 'account_id'}
            for table, field in state_tables.items():
                prefix = 'SELECT * FROM ' + table
                if sql == prefix or sql.startswith(prefix + ' WHERE '):
                    qualified = 'operacional.alertad_v2_' + kind + '_' + table
                    native = native.replace('SELECT * FROM ' + qualified, 'SELECT state.* FROM ' + qualified + ' state JOIN '
                        'operacional.alertad_v2_scope_accounts active ON active.account_sid=state.' + field +
                        ' AND active.revision=(SELECT revision FROM operacional.alertad_v2_scope_head WHERE singleton=1)')
            if 'ORDER BY finished_at DESC LIMIT' in native:
                native = native.replace('ORDER BY finished_at DESC LIMIT', 'ORDER BY finished_at DESC,source_order DESC LIMIT')
            if insert is not None:
                raise ValueError('renderer cannot insert')
            statements[kind, sql] = native
    lines = ['"""Generated closed readonly projection catalog; see build_alertad_v2_projection_queries.py."""', '', 'QUERIES = {']
    for key, native in sorted(statements.items()):
        lines.append('    ' + repr(key) + ': ' + repr(native) + ',')
    return '\n'.join([*lines, '}', ''])


if __name__ == '__main__':
    OUTPUT.write_text(generated(), encoding='utf-8', newline='\n')
    print('Closed readonly projection catalog generated.')
