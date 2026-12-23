"""Developer-only reproducible generation of the closed V1 SQL registry."""
import argparse
import ast
import json
from pathlib import Path
import re
import sys
import textwrap

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services.alertad_v1_schema import COLUMNS

METHODS = ('add_event', '_resolve_event_identity', '_advance_checkpoint', 'get_checkpoint',
    'advance_checkpoint', 'get_event_snapshot', 'claim_delivery_attempt',
    'complete_delivery_attempt', 'abandon_delivery_claim', 'recover_abandoned_claims',
    'finalize_exhausted_uncertain', 'pending_deliveries', 'blocked_deliveries', 'event_count',
    'record_occurrence', '_insert_occurrence', 'occurrence_count', 'resolve_occurrence',
    'list_occurrences', 'sync_monitored_accounts', '_add_account_alert', 'add_authentication_event',
    'add_lockout_event', '_reconcile_lockout_attempts', 'due_lockout_checks', 'get_lockout_state',
    'finish_lockout_check', 'status_counts', 'operational_status', 'record_delivery_attempt',
    'attention_report_rows')
SOURCES = {
    'persistence.py': {'EventStore': METHODS, None: ('_has_multiple_authentication_origins',)},
    'sentinel_read.py': {'SentinelAlertReader': ('list_recent', 'list_password_expiry_notices',
        '_account_alert_context', 'list_authentications', 'list_accounts',
        'list_lockout_history', 'monthly_summary', 'status')},
    'password_expiry.py': {None: ('_read', '_write')},
    'manual_refresh.py': {None: ('read', 'write')},
}
TOKEN = re.compile(r"'(?:[^']|'')*'|:[a-zA-Z_]\w*|[a-zA-Z_]\w*|\?")


def collect():
    queries = set()
    for filename, scopes in SOURCES.items():
        tree = ast.parse((ROOT / 'services/alertad_v1/src/alertad' / filename).read_text(encoding='utf-8'))
        for class_name, names in scopes.items():
            nodes = tree.body if class_name is None else next(
                node.body for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
            for function in nodes:
                if not isinstance(function, ast.FunctionDef) or function.name not in names:
                    continue
                for node in ast.walk(function):
                    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr not in ('execute', 'executemany'):
                        continue
                    expr = node.args[0]
                    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                        queries.add(' '.join(expr.value.split()))
                    elif isinstance(expr, ast.JoinedStr) and function.name == 'list_occurrences':
                        for condition in ('', 'WHERE resolved_at_utc IS NULL'):
                            query = ''.join(part.value if isinstance(part, ast.Constant) else condition for part in expr.values)
                            queries.add(' '.join(query.split()))
                    else:
                        raise ValueError('SQL source requires explicit review')
    return queries


def compile_query(original):
    ignored = original.startswith('INSERT OR IGNORE INTO ')
    base = original.replace('INSERT OR IGNORE INTO ', 'INSERT INTO ', 1) if ignored else original
    base = re.sub(r'\? IS NULL', 'CAST(? AS text) IS NULL', base)
    base = base.replace('SUM(after_lockout)', 'CAST(SUM(after_lockout) AS bigint)')
    base = re.sub(r'([a-zA-Z_][\w.]*) COLLATE NOCASE',
                  r'''translate(\1,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz') COLLATE "C"''', base)
    insert = re.match(r'INSERT INTO (\w+)\s*(\(|VALUES)', base)
    table = insert.group(1) if insert else None
    if table and insert.group(2) == 'VALUES':
        fields = ','.join('"' + column[0] + '"' for column in COLUMNS[table])
        base = re.sub(r'^(INSERT INTO \w+)\s+VALUES', lambda m: m.group(1) + ' (' + fields + ') VALUES', base)
    named = any(match.group().startswith(':') for match in TOKEN.finditer(original))

    def replace(match):
        token = match.group()
        if token.startswith("'"):
            return token.replace('%', '%%')
        if token.startswith(':'):
            return '%(' + token[1:] + ')s'
        if token == '?':
            return '%s'
        if token in COLUMNS:
            if base[match.end():].startswith('.'):
                return 'alertad_v1_' + token
            previous = re.search(r'([a-zA-Z_]\w*)\s*$',base[:match.start()])
            if previous and previous.group(1).upper() in {'FROM','JOIN','INTO','UPDATE'}:
                return 'operacional.alertad_v1_' + token
            # Projection aliases such as AS events are not table references.
            return token
        return token

    sql = TOKEN.sub(replace, base)
    if table:
        fields = 'source_order, occurrence_id, ' if table == 'operational_occurrences' else 'source_order, '
        slot = '%(_source_order)s, ' if named else ('%s, %s, ' if table == 'operational_occurrences' else '%s, ')
        sql = re.sub(r'^(INSERT INTO [\w.]+\s*\()', lambda m: m.group() + fields, sql, count=1)
        sql = re.sub(r'\bVALUES\s*\(', lambda m: m.group() + slot, sql, count=1)
    if ignored:
        sql += ' ON CONFLICT DO NOTHING'
    if original.startswith('SELECT COUNT(*) FROM ('):
        sql += ' AS limited_auth_origins'
    return sql, table, named


def render():
    def strings(value, indent):
        parts = textwrap.wrap(value, 95, break_long_words=False, break_on_hyphens=False)
        return '\n'.join(' ' * indent + json.dumps(part + (' ' if i < len(parts)-1 else ''), ensure_ascii=False)
                         for i, part in enumerate(parts))
    lines = ['"""Generated closed SQL registry. Rebuild with tools/manual/build_alertad_v1_core_sql.py."""', '', 'METHODS = (']
    lines += ['    ' + repr(name) + ',' for name in METHODS]
    lines += [')', '', 'SQL_RULES = {']
    for original in sorted(collect()):
        sql, table, named = compile_query(original)
        lines += ['    (', strings(original, 8), '    ): (', strings(sql, 8) + ',',
                  '        ' + repr(table) + ',', '        ' + repr(named) + ',', '    ),']
    return '\n'.join(lines + ['}', ''])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    path = ROOT / 'services/alertad_v1_core_sql.py'
    rendered = render()
    if args.write:
        path.write_text(rendered, encoding='utf-8')
    else:
        raise SystemExit(0 if path.read_text(encoding='utf-8') == rendered else 1)
