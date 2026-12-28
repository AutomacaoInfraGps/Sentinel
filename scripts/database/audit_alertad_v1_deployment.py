"""Read-only deployment evidence before changing the V1 worker task."""
import importlib.util
import json
import ntpath
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MAX_FILE = 1024 * 1024
MODULES = ('cli.py', 'worker.py', 'persistence.py', 'manual_refresh.py',
           'sentinel_read.py', 'config.py')


def split_command(text):
    """Windows argument quoting; no shell evaluation or variable expansion."""
    if not isinstance(text, str) or len(text) > 32768:
        raise ValueError('comando_invalido')
    result, word, quoted, active, index = [], [], False, False, 0
    while index < len(text):
        char = text[index]
        if char in ' \t\r\n' and not quoted:
            if active:
                result.append(''.join(word))
                word, active = [], False
            index += 1
            continue
        active = True
        if char == '\\':
            end = index
            while end < len(text) and text[end] == '\\':
                end += 1
            count = end - index
            if end < len(text) and text[end] == '"':
                word.extend('\\' * (count // 2))
                if count % 2:
                    word.append('"')
                else:
                    quoted = not quoted
                index = end + 1
            else:
                word.extend('\\' * count)
                index = end
        elif char == '"':
            quoted = not quoted
            index += 1
        else:
            word.append(char)
            index += 1
    if quoted:
        raise ValueError('aspas_abertas')
    if active:
        result.append(''.join(word))
    return result


def canonical(value):
    if not isinstance(value, str) or not re.match(r'^[A-Za-z]:[\\/]', value):
        return None
    if any(char in value for char in ('$', '%', '\x00', '\r', '\n')):
        return None
    return ntpath.normcase(ntpath.normpath(value))


def option(tokens, *names):
    selected = [tokens[i + 1] for i, item in enumerate(tokens[:-1])
                if item.casefold() in names]
    # Repeated options are ambiguous; do not silently pick one.
    return selected[0] if len(selected) == 1 else None


def local_bytes(path):
    """Read a bounded local ordinary file, rejecting redirected components."""
    if canonical(str(path)) is None:
        raise ValueError('caminho_nao_local_literal')
    path = Path(path)
    for part in (path, *path.parents):
        info = part.lstat()
        if getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('caminho_redirecionado')
    with path.open('rb') as handle:
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError('arquivo_acima_limite')
    return data


def inspect_command(command, web_database, *, read=local_bytes, repository=ROOT,
                    present=lambda value: Path(value).is_file()):
    tokens = split_command(command)
    lower = [item.casefold() for item in tokens]
    database = option(tokens, '-database', '--database')
    if 'worker' in lower:
        position = lower.index('worker')
        if position + 1 < len(tokens):
            database = tokens[position + 1]
    settings = option(tokens, '-settings', '--settings')
    graph = option(tokens, '-environmentfile', '--env-file')
    sentinel = option(tokens, '-sentinelenvironmentfile', '--sentinel-environment')
    scope = option(tokens, '-accountscope', '--account-scope')
    paths = [item for item in tokens if canonical(item)]
    launchers = [item for item in paths if ntpath.basename(item).casefold() == 'alertad.py']
    wrappers = [item for item in paths if ntpath.basename(item).casefold() == 'run_worker.ps1']
    package = None
    if len(launchers) == 1:
        package = ntpath.dirname(launchers[0])
    elif len(wrappers) == 1:
        package = ntpath.dirname(ntpath.dirname(wrappers[0]))
    compared = matched = 0
    if package:
        for name in MODULES:
            try:
                deployed = read(ntpath.join(package, 'src', 'alertad', name))
                embedded = (repository / 'services' / 'alertad_v1' / 'src' / 'alertad' / name).read_bytes()
                compared += 1
                matched += deployed.replace(b'\r\n', b'\n') == embedded.replace(b'\r\n', b'\n')
            except (OSError, ValueError):
                pass
    files = {}
    for label, value in (('configuracao_worker', settings), ('ambiente_graph', graph),
                         ('ambiente_sentinel', sentinel), ('escopo_contas', scope)):
        if canonical(value):
            try:
                # Metadata only: never read Graph credential/environment contents.
                present_value = bool(present(value))
            except (OSError, ValueError):
                present_value = False
        else:
            present_value = None
        files[label] = {'argumento_literal_local': canonical(value) is not None,
                        'arquivo_presente': present_value}
    settings_valid = None
    if canonical(settings):
        try:
            settings_valid = isinstance(json.loads(read(settings).decode('utf-8-sig')), dict)
        except (OSError, ValueError, TypeError, AttributeError, UnicodeError):
            settings_valid = False
    expected = canonical(web_database)
    return {
        'comando_worker_reconhecido': bool(launchers or wrappers),
        'entrada': 'launcher_python' if launchers else 'wrapper_padrao' if wrappers else 'nao_identificada',
        'database_literal_identificado': canonical(database) is not None,
        'database_confere_com_configuracao_web': canonical(database) == expected if canonical(database) and expected else None,
        'instalacao_embutida_no_repositorio': canonical(package) == canonical(str(repository / 'services' / 'alertad_v1')) if package else None,
        'modulos_comparados': compared,
        'modulos_iguais_ao_repositorio': matched,
        'configuracao_worker_json_objeto': settings_valid,
        'arquivos_declarados': files,
        'once_declarado': '--once' in lower or '-once' in lower,
        'initialize_at_end_declarado': '--initialize-at-end' in lower or '-initializeatend' in lower,
        'dry_run_declarado': '--dry-run' in lower or '-dryrun' in lower,
        'parametros_literais_nao_comprovam_ambiente_efetivo': True,
    }


def report(inventory, web_database, *, read=local_bytes, repository=ROOT,
           present=lambda value: Path(value).is_file()):
    tasks, processes = inventory.get('tasks', []), inventory.get('processes', [])
    if not isinstance(tasks, list) or not isinstance(processes, list) or len(tasks) > 100 or len(processes) > 100:
        raise ValueError('inventario_invalido')
    output = []
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError('tarefa_invalida')
        item = {key: task.get(key) is True for key in ('enabled', 'running', 'account_matches_console')}
        item['acoes'] = []
        for action in task.get('actions', []):
            try:
                item['acoes'].append(inspect_command(action, web_database, read=read, repository=repository, present=present))
            except (ValueError, TypeError):
                item['acoes'].append({'comando_worker_reconhecido': False})
        output.append(item)
    active = []
    for process in processes:
        try:
            active.append(inspect_command(process, web_database, read=read, repository=repository, present=present))
        except (ValueError, TypeError):
            active.append({'comando_worker_reconhecido': False})
    return {'modo': 'preflight_deployment_alertad_v1_somente_leitura',
            'tarefas_v1': output, 'processos_python_v1': active,
            'consulta_processos_confirmada': inventory.get('process_query_ok') is True,
            'associacao_entre_tarefa_e_processo_nao_comprovada': True,
            'ambiente_efetivo_graph_e_conta_do_processo_nao_comprovados': True,
            'sqlite_lido': False, 'tarefas_alteradas': False, 'workers_reiniciados': False,
            'backend_alterado': False, 'envios_executados': False,
            'contas_comandos_caminhos_configuracoes_e_segredos_exportados': False}


def main():
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError('inventario_acima_limite')
        inventory = json.loads(raw.decode('utf-8-sig'))
        config = json.loads(local_bytes(str(ROOT / 'environment.json')).decode('utf-8-sig'))
        section = config.get('alertad', {})
        web_database = section.get('sqlite_path') if isinstance(section, dict) else None
        result = report(inventory, web_database)
        result['configuracao_web_lida_sem_exportar_valores'] = True
        result['override_database_no_console_presente'] = 'SENTINEL_ALERTAD_SQLITE_PATH' in os.environ
        result['interpretador_alvo'] = {
            'python': '.'.join(map(str, sys.version_info[:3])),
            'dependencias_disponiveis': {name: importlib.util.find_spec(name) is not None
                for name in ('psycopg', 'msal', 'dotenv', 'requests', 'win32evtlog')},
        }
        # Only a read-only SQL identity check under the current Windows account.
        try:
            import psycopg
            from services.operational_postgres_credentials import read_collector_password
            with psycopg.connect(host='127.0.0.1', port=5433, dbname='sentinel',
                    user='sentinel_collector', password=read_collector_password(),
                    connect_timeout=5, options='-c default_transaction_read_only=on -c search_path=pg_catalog') as db:
                with db.cursor() as cursor:
                    cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                    result['sql_sob_conta_console_confirmado'] = cursor.fetchone() == ('sentinel', 'sentinel_collector', 5433)
        except Exception:
            result['sql_sob_conta_console_confirmado'] = False
        result['gravacoes_sql_executadas'] = False
        print(json.dumps(result, indent=2))
        return 0
    except Exception:
        print(json.dumps({'modo': 'preflight_deployment_alertad_v1_nao_confirmado',
            'alteracoes_executadas': False, 'segredos_exportados': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
