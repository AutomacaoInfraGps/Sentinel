"""Executa revisões incorporadas, valida documentos e publica no sino interno."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import threading
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import UUID, uuid4
from filelock import FileLock, Timeout
from .settings import AREAS, CODE_ROOT, DATA_ROOT, configuration_diagnostics, configuration_issues, load_settings
from .notifications import store_audit_execution, MAX_FAILURE_MESSAGE_LENGTH
from .metrics import CaptureMetrics
from .automation.src.validar_documentos import validate as validate_docx
from .automation.src.export_domain_users import validate_xlsx
from .ad_v2 import OUTPUTS as AD_V2_OUTPUTS, SUCCESS_BY_OUTPUT as AD_V2_SUCCESS_BY_OUTPUT, final_documents as ad_v2_documents, validate_document as validate_ad_v2, is_success as ad_v2_success

def validate(path):
    if path.name in AD_V2_OUTPUTS.values():
        return validate_ad_v2(path)
    return validate_xlsx(path) if path.suffix.lower() == '.xlsx' else validate_docx(path)

from .process_guard import ProcessGuard
from .documents import approve_documents
from .recovery import preserve_evidence, prepare_recovery, recovery_available, clear_recovery_pngs
from .attribution import validate_attribution
from .service_account import service_credentials, start_ad_service_process, ServiceAccountError
from .errors import ReviewBusyError, MESSAGES, failure_code
from .persistence import JobStore
from .outcomes import classify
from .activity import CollectionActivity, STEPS
from .collector_diagnostics import CollectorOutput, launch_failure, save_diagnostic

ALLOWED_MODES = frozenset({'completa', 'somente_montagem'})

COLLECTION_FAILURES = {
    'windows': 'Não foi possível concluir a coleta do AD. Confirme a sessão Windows ativa e desbloqueada, RSAT e as permissões de leitura do domínio.',
    'linux': 'Não foi possível concluir a coleta de Linux. Confirme a disponibilidade do Zabbix e do Grafana e os acessos cadastrados no cofre.',
    'admanager': 'Não foi possível concluir a coleta do ADManager Plus. Confirme se o serviço está acessível, a URL HTTP está correta e o acesso foi cadastrado no cofre.',
    'firewalls': 'Não foi possível concluir a coleta de Firewalls. Confirme FortiAnalyzer, FortiManager, ADOMs e os acessos cadastrados no cofre.',
}

PROGRESS_MESSAGES = {
    'windows_v2_partial': 'documentos AD V2 gerados com pendências; conferir as evidências de falha',
    'windows_aborted': 'revisão AD encerrada após cinco regionais consecutivas com falha',
    'preparing': 'preparando a execução',
    'collecting': 'iniciando a coleta',
    'collected': 'coleta concluída',
    'collecting_done': 'finalizando a coleta',
    'assembling': 'montando o documento',
    'assembled': 'documento montado; iniciando validação',
    'linux_zabbix_login': 'acessando o Zabbix',
    'linux_zabbix_users': 'coletando usuários do Zabbix',
    'linux_grafana_login': 'acessando o Grafana',
    'linux_grafana_users': 'coletando usuários do Grafana',
    'linux_grafana_pages': 'capturando páginas do Grafana',
    'admanager_login': 'acessando o ADManager Plus',
    'admanager_settings': 'coletando configurações do ADManager Plus',
    'admanager_delegation': 'coletando delegações do ADManager Plus',
    'admanager_logout': 'encerrando a sessão do ADManager Plus',
    'fortianalyzer_login': 'acessando o FortiAnalyzer',
    'fortianalyzer_adom': 'coletando o ADOM do FortiAnalyzer',
    'fortimanager_login': 'acessando o FortiManager',
    'fortimanager_adom': 'coletando o ADOM do FortiManager',
    'firewall_devices': 'coletando dispositivos gerenciados',
    'windows_plan': 'preparando o plano de Servidores Windows',
    'windows_users': 'exportando usuarios habilitados do AD para Excel',
    'windows_inventory': 'atualizando o inventário de Servidores Windows',
    'windows_capture': 'iniciando as capturas de Servidores Windows',
    'windows_capturing': 'capturando evidências do AD',
    'windows_archive': 'preparando as evidências de Servidores Windows',
    'windows_server_manager': 'capturando o Server Manager',
    'windows_aduc': 'abrindo o Active Directory Users and Computers',
    'windows_initial': 'capturando o bloco inicial do Active Directory',
    'windows_sections': 'capturando seções do Active Directory',
}


def _child_environment(root):
    # Nao repassar senhas/API keys de outros modulos para os coletores.
    allowed = {'systemroot', 'windir', 'systemdrive', 'comspec', 'path', 'pathext', 'temp', 'tmp',
               'userprofile', 'appdata', 'localappdata', 'programfiles', 'programfiles(x86)',
               'programdata', 'public', 'username', 'userdomain', 'logonserver', 'psmodulepath',
               'sentinel_ad_bot_account', 'sentinel_ad_local_gpo_id'}
    result = {key: value for key, value in os.environ.items() if key.casefold() in allowed}
    result.update(SENTINEL_ACCESS_REVIEW_HOME=str(root.resolve()), SENTINEL_ACCESS_REVIEW_CODE=str(CODE_ROOT),
                  SENTINEL_ACCESS_REVIEW_PYTHON=sys.executable, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    return result


def _record_collector_diagnostic(root, work_root, execution_id, area, attempt, diagnostic):
    """Registra contexto de execução e códigos, sem conteúdo dos arquivos de entrada."""
    diagnostic = dict(diagnostic, python=sys.executable, python_version=sys.version.split()[0],
                      working_directory=str(root), collection_directory=str(work_root),
                      script_present=(CODE_ROOT / 'execute.ps1').is_file(),
                      config_present=(work_root / 'config' / f'{area}.json').is_file(),
                      credential_manifest_present=(root / 'credentials' / 'credentials.json').is_file())
    logger = logging.getLogger(__name__)
    logger.log(logging.WARNING if diagnostic.get('returncode') != 0 else logging.INFO,
               'review=%s area=%s stage=subprocess attempt=%s diagnostic=%s',
               execution_id, area, attempt, json.dumps(diagnostic, ensure_ascii=False))
    try:
        return save_diagnostic(root, execution_id, area, attempt, diagnostic)
    except OSError as exc:
        logger.warning('review=%s area=%s code=COLLECTOR_DIAGNOSTIC_WRITE_FAILED exception_type=%s',
                       execution_id, area, type(exc).__name__)
        return None


class AccessReviewRunnerError(RuntimeError):
    pass


def cancellation_path(root, job_id):
    from uuid import UUID
    return Path(root) / 'runtime' / f'cancel-{UUID(str(job_id)).hex}.flag'


def _selected_audits(audit_ids):
    selected = list(AREAS) if audit_ids is None else audit_ids
    if not isinstance(selected, list) or not selected or any(not isinstance(a, str) or a not in AREAS for a in selected) or len(set(selected)) != len(selected):
        raise AccessReviewRunnerError('Selecione uma ou mais areas validas, sem repeticoes.')
    return selected


def _failure_message(area, mode):
    if mode == 'somente_montagem':
        return (f'Não foi possível gerar novamente o documento de {AREAS[area][0]}. '
                'As evidências podem ter sido alteradas após a verificação; execute uma revisão completa para renová-las.')
    return COLLECTION_FAILURES[area]


def _failure_summary(message):
    """O resumo persistido é curto; o diagnóstico completo fica no log técnico."""
    if len(message) <= MAX_FAILURE_MESSAGE_LENGTH:
        return message
    suffix = '… Consulte os detalhes no relatório e nos logs da execução.'
    prefix = message[:MAX_FAILURE_MESSAGE_LENGTH-len(suffix)].rsplit(' ', 1)[0]
    return prefix + suffix


def _read_progress(path):
    try:
        if not path.is_file() or path.stat().st_size > 4096:
            return None
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        stage = value.get('stage') if isinstance(value, dict) else None
        percent = value.get('percent') if isinstance(value, dict) else None
        if stage not in PROGRESS_MESSAGES or isinstance(percent, bool) or not isinstance(percent, int):
            return None
        result = {'stage': stage, 'percent': max(0, min(100, percent))}
        current, total = value.get('current'), value.get('total')
        if all(isinstance(item, int) and not isinstance(item, bool) for item in (current, total)) and 0 <= current <= total <= 1000:
            result.update(current=current, total=total)
        return result
    except (OSError, ValueError):
        return None


def _progress_message(value):
    message = PROGRESS_MESSAGES[value['stage']]
    if value['stage'] in {'windows_sections', 'windows_capturing', 'firewall_devices'} and value.get('total'):
        message = f"{message} ({value['current']} de {value['total']})"
    return message


def _drain_details(path, offset, report, area, metrics=None, activity=None, progress=None):
    """Le somente eventos produzidos pela tentativa atual, com limites."""
    try:
        if not path.is_file() or path.stat().st_size > 2_000_000:
            return offset
        with path.open('r', encoding='utf-8') as stream:
            stream.seek(offset)
            for _ in range(500):
                line_start = stream.tell()
                line = stream.readline(4096)
                if not line:
                    break
                if not line.endswith('\n'):
                    # The PowerShell producer may still be appending this event.
                    stream.seek(line_start)
                    break
                try:
                    item = json.loads(line)
                    if 'metric' in item:
                        if metrics is not None:
                            metrics.observe(item)
                        continue
                    clean = lambda value, limit: ''.join(c if c.isprintable() else ' ' for c in str(value))[:limit]
                    code = item.get('code')
                    if code is not None and code not in STEPS:
                        continue
                    stage = STEPS[code] if code else clean(item.get('stage', ''), 120)
                    target = clean(item.get('target', ''), 160)
                    state = item.get('status')
                    if state not in {'running', 'completed', 'warning', 'failed'}:
                        continue
                    error = str(item.get('error_type', ''))[:64]
                    message = f'{AREAS[area][0]} — {stage}'
                    if code:
                        message = f'[{code}] {message}'
                        current, total = item.get('current'), item.get('total')
                        if (code == 'AD_CAPTURE_PROGRESS' and state == 'completed' and callable(progress)
                                and type(current) is int and type(total) is int and 0 <= current <= total <= 100000 and total):
                            progress(dict(stage='windows_capturing', percent=18 + int(58 * current / total),
                                          current=current, total=total))
                        if (type(current) is int and type(total) is int and 0 <= current <= total <= 100000 and total):
                            message += f' ({current}/{total})'
                        if state == 'completed':
                            message += ' — concluído'
                        elif state in {'warning', 'failed'}:
                            message += ' — com pendência'
                    if target:
                        message += f' | Alvo: {target}'
                    if error:
                        supplied_code = item.get('error_code')
                        error_code = supplied_code if isinstance(supplied_code, str) and supplied_code in MESSAGES else failure_code(error)
                        logging.getLogger(__name__).warning('review_event=%s area=%s stage=%s target=%s exception_type=%s code=%s',
                            path.name, area, stage, target, error, error_code)
                        if code:
                            numbers = {key: item[key] for key in ('hresult', 'script_line', 'path_length')
                                       if type(item.get(key)) is int and abs(item[key]) <= 2**32}
                            operation = item.get('operation')
                            operation = operation if operation in {'SAVE_PNG', 'COPY_SCREEN'} else 'UNSPECIFIED'
                            logging.getLogger(__name__).warning('review_event=%s code=%s operation=%s inner_type=%s native=%s',
                                path.name, error_code, operation, clean(item.get('inner_type', ''), 64), numbers)
                        hints = {'TimeoutError': 'O elemento ou sistema não respondeu no prazo.',
                                 'ValueError': 'Os dados ou a estrutura encontrada diferem do esperado.',
                                 'PermissionError': 'A conta não possui acesso ao recurso.',
                                 'RuntimeError': 'A operação ou elemento esperado não pôde ser concluído.'}
                        message += f' | [{error_code}] {hints.get(error, MESSAGES[error_code])}'
                    report(area, state, message)
                    if activity:
                        activity.observe(code or 'COLLECTOR_EVENT', message, state)
                except (ValueError, TypeError, AttributeError):
                    continue
            return stream.tell()
    except OSError:
        return offset


def _wait_with_progress(process, timeout, progress_file, callback, tick=None, cancelled=None, heartbeat=None):
    if not hasattr(process, 'poll'):
        return process.wait(timeout=timeout)
    deadline = time.monotonic() + timeout
    last_value = None
    while True:
        if callable(cancelled) and cancelled():
            _terminate_tree(process)
            raise AccessReviewRunnerError('Execução interrompida pelo operador. As evidências existentes foram preservadas.')
        if callable(tick):
            tick()
        value = _read_progress(progress_file)
        if value != last_value:
            last_value = value
            if value and callable(callback):
                callback(value)
        returncode = process.poll()
        if returncode is not None:
            value = _read_progress(progress_file)
            if value != last_value and value and callable(callback):
                callback(value)
            return returncode
        if callable(heartbeat):
            heartbeat()
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(getattr(process, 'args', 'access-review'), timeout)
        time.sleep(.35)


def _windows_failure_message(root, started_ns, document_created):
    startup_failure = root / 'dados/execucoes/ServidoresWindows/Falha-Executor-AD.json'
    try:
        if startup_failure.stat().st_mtime_ns >= started_ns and startup_failure.stat().st_size <= 16384:
            startup = json.loads(startup_failure.read_text(encoding='utf-8-sig'))
            code = startup.get('Codigo')
            if code in {'INPUT_FILE_MISSING', 'ACCESS_DENIED', 'COLLECTOR_START_FAILED'}:
                clean = lambda value: str(value).replace('\r', ' ').replace('\n', ' ')[:240]
                logging.getLogger(__name__).warning('review_started_ns=%s area=windows code=%s stage=%s exception_type=%s error_id=%s script=%s line=%s',
                    started_ns, code, clean(startup.get('Etapa')), clean(startup.get('TipoExcecao')),
                    clean(startup.get('IdErro')), clean(startup.get('Script')), clean(startup.get('Linha')))
                return f'[{code}] {MESSAGES[code]} Registro: Falha-Executor-AD.json.'
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        from .ad_v2 import read_result
        result = read_result(root, started_ns)
        failures = result.get('FalhasColeta', [])
        for failure in failures:
            logging.getLogger(__name__).warning('review_started_ns=%s area=windows stage=%s target=%s source_code=%s',
                started_ns, failure.get('Etapa'), failure.get('Alvo'), failure.get('Codigo'))
        controls = result.get('ControlesComFalha', [])
        assembly_failures = result.get('Falhas', [])
        names = list(dict.fromkeys(controls + [f.get('Alvo', '') for f in failures]))
        summary = '; '.join(name for name in names[:10] if name)
        return (f'AD V2: {len(failures)} falha(s) de coleta, {len(controls)} evidência(s) com pendência '
                f'e {len(assembly_failures)} falha(s) de montagem. '
                + (f'Alvos: {summary}. ' if summary else '')
                + ' '.join(dict.fromkeys(f'[{failure_code(f.get("Codigo", ""))}] {MESSAGES[failure_code(f.get("Codigo", ""))]}' for f in failures))
                + ' Confira o relatório gerado e as justificativas das evidências.')
    except (OSError, ValueError, KeyError, TypeError):
        pass
    result_path = root / 'dados' / 'execucoes' / 'ServidoresWindows' / 'Resultado-Teste-Completo.json'
    try:
        if result_path.stat().st_mtime_ns < started_ns:
            raise ValueError()
        result = json.loads(result_path.read_text(encoding='utf-8-sig'))
        steps = result.get('etapas') if isinstance(result, dict) else None
        failed = [name for name, state in steps.items() if isinstance(name, str) and str(state).startswith('FALHA')]
        if not failed:
            raise ValueError()
        labels = []
        if 'Server Manager' in failed:
            labels.append('Server Manager')
        if 'Bloco inicial' in failed:
            labels.append('bloco inicial do Active Directory')
        section_count = len([name for name in failed if name not in {'Server Manager', 'Bloco inicial'}])
        if section_count:
            labels.append(f'{section_count} seção(ões) do Active Directory')
        prefix = ('O documento chegou a ser montado, mas ' if document_created else '')
        return (f"{prefix}a coleta de Servidores Windows registrou falha em {', '.join(labels)}. "
                'Os últimos prints podem existir mesmo quando uma etapa anterior ficou incompleta.')
    except (OSError, TypeError, ValueError):
        return COLLECTION_FAILURES['windows']


def runner_status(*, root=DATA_ROOT, selected=None, mode='completa'):
    diagnostics = configuration_diagnostics(root, selected, mode)
    from .automate import enabled as automate_enabled
    if mode == 'completa' and (selected is None or 'windows' in selected or automate_enabled()):
        try:
            service_credentials()
        except ServiceAccountError:
            diagnostics.append({'code': 'ad_service_account_unavailable', 'area': 'windows' if selected is None or 'windows' in selected else selected[0],
                'message': 'A conta de serviço da Revisão de Acessos não está disponível.',
                'action': 'Cadastre o acesso AD no cofre DPAPI da conta Windows que executa o Sentinel.'})
    issues = [f"{item['message']} {item['action']}" for item in diagnostics]
    return {'configured': not issues, 'available': not issues, 'issues': issues,
            'diagnostics': diagnostics,
            'message': ('Revisão de Acessos pronta para executar.' if not issues else
                        'Há pendências nas revisões selecionadas. Abra a ajuda para saber como resolver.')}


def _terminate_tree(process):
    if os.name == 'nt':
        stopped = subprocess.run(['taskkill.exe', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if stopped.returncode and getattr(process, 'context_path', None) and process.poll() is None:
            process.kill()
    else:
        process.kill()
    process.wait(timeout=15)


def run_access_review(mode, *, root=DATA_ROOT, **kwargs):
    from .session_gate import desktop_lease
    from contextlib import nullcontext
    with desktop_lease(root) if mode == 'completa' else nullcontext():
        return _run_access_review(mode, root=root, **kwargs)


def _run_access_review(mode, *, audit_ids=None, windows_output='ambos', windows_servers=None, progress=None, event=None, root=DATA_ROOT,
                      popen_factory=subprocess.Popen, execution_id=None, source_execution_id=None, attribution=None):
    try:
        attribution = validate_attribution(attribution) if attribution is not None else None
    except ValueError:
        raise AccessReviewRunnerError('Contexto de autoria inválido.') from None
    if mode not in ALLOWED_MODES:
        raise AccessReviewRunnerError('Modo de execucao invalido.')
    selected = _selected_audits(audit_ids)
    from .server_selection import normalize_selection
    windows_servers = normalize_selection(windows_servers)
    if windows_servers is not None and ('windows' not in selected or windows_output == 'xlsx' or mode != 'completa'):
        raise ValueError('A seleção de servidores se aplica à coleta de evidências Windows.')
    if windows_output not in AD_V2_SUCCESS_BY_OUTPUT or ('windows' not in selected and windows_output != 'ambos'):
        raise AccessReviewRunnerError('Seleção da coleta de Servidores Windows inválida.')
    execution_id = execution_id or str(uuid4())
    root = Path(root)
    abort_batch = threading.Event()
    cancel_file = cancellation_path(root, execution_id) if execution_id else None
    def check_cancelled():
        if abort_batch.is_set() or (cancel_file and cancel_file.exists()):
            raise AccessReviewRunnerError('Execução interrompida pelo operador. As evidências existentes foram preservadas.')
    check_cancelled()
    from services import access_review_configuration_storage as configurations
    primary_configuration = configurations.enabled()
    configuration_root = root
    if primary_configuration:
        configurations.prepare(root,execution_id,source_identifier=source_execution_id)
        configuration_root = root/'runtime/c'/UUID(str(execution_id)).hex
    if source_execution_id:
        issues = []
    elif primary_configuration:
        issues = configuration_issues(root,selected,mode,configuration_root=configuration_root)
    else:
        issues = configuration_issues(root,selected,mode)
    if source_execution_id and (mode != 'somente_montagem' or any(
        not recovery_available(root, source_execution_id, area, verify_hash=True) for area in selected
    )):
        raise AccessReviewRunnerError('As evidências da execução original não estão disponíveis para gerar os documentos.')
    if issues:
        raise AccessReviewRunnerError(' '.join(issues))
    config = load_settings(configuration_root)
    lock = FileLock(str(root / 'execution.lock'))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise ReviewBusyError() from exc
    store = JobStore(root)
    now = time.time()
    import psutil
    shared_job = {'id': execution_id, 'kind': 'revisao_acessos', 'status': 'running',
                  'created_at': now, 'updated_at': now, 'percent': 1,
                  'message': 'Preparando a revisão.', 'detail': '',
                  'meta': {'mode': mode, 'audits': selected, 'windows_output': windows_output, 'windows_servers': windows_servers,
                           'attribution': attribution, 'execution_started_at': now, 'events': [],
                           '_external_process': {'pid': os.getpid(), 'created': psutil.Process().create_time()}}}
    try:
        standalone = store.claim(shared_job)
    except Exception:
        lock.release()
        raise
    from .storage import collection_home
    persisted = store.get(execution_id)
    created_at = persisted['created_at']
    try:
        collection_root = collection_home(root, execution_id, attribution, created_at)
        if collection_root != root:
            relative = collection_root.resolve().relative_to(root.resolve()).as_posix()
            persisted['meta']['collection_home'] = relative
            shared_job['meta']['collection_home'] = relative
            store.save(persisted)
    except Exception:
        if standalone:
            shared_job.update(status='failed',message='Não foi possível preparar a pasta isolada da revisão.',updated_at=time.time())
            store.save(shared_job)
        lock.release()
        raise
    rows = []
    batch_documents = []
    removed = 0
    pool = None
    desktop_released = threading.Event()
    callback_lock = threading.RLock()
    area_progress = {area: 0 for area in selected}
    def report(area, state, message):
        with callback_lock:
            if standalone:
                events = shared_job['meta']['events']
                events.append({'audit_id': area, 'status': state, 'message': message,
                               'occurred_at': datetime.now(timezone.utc).isoformat()})
                shared_job['meta']['event_count'] = shared_job['meta'].get('event_count', 0) + 1
                shared_job['meta']['events'] = events[-1000:]
                shared_job['updated_at'] = time.time()
                store.save(shared_job)
            if callable(event):
                event(area, state, message)
    def update_progress(area, percent, message):
        with callback_lock:
            area_progress[area] = max(area_progress[area], percent)
            if standalone:
                shared_job.update(percent=int(2 + sum(area_progress.values()) / (100 * len(selected)) * 93),
                                  message=message, updated_at=time.time())
                store.save(shared_job)
            if callable(progress):
                progress(int(2 + sum(area_progress.values()) / (100 * len(selected)) * 93), message)
    try:
        child_env = _child_environment(root)
        # Nao herdar autoria de outro job/ambiente; somente o contexto do back atual.
        if attribution:
            child_env['SENTINEL_ACCESS_REVIEW_TRIGGER'] = attribution['trigger']
            child_env['SENTINEL_ACCESS_REVIEW_REQUESTER'] = attribution['requester'] or ''
        def run_area(area):
            check_cancelled()
            work_root = prepare_recovery(root, source_execution_id, area, execution_id) if source_execution_id else collection_root
            label, folder = AREAS[area]
            area_output = windows_output
            started_at = datetime.now(timezone.utc).isoformat()
            capture_metrics = CaptureMetrics(area)
            ok = False
            friendly = ''
            error_code = 'COLLECTION_FAILED'
            highest_area_progress = 0
            last_progress_value = None
            collection_complete = mode == 'somente_montagem'

            def publish_area_progress(value):
                nonlocal highest_area_progress, last_progress_value
                changed_stage = not last_progress_value or last_progress_value['stage'] != value['stage']
                last_progress_value = value
                highest_area_progress = max(highest_area_progress, value['percent'])
                update_progress(area, highest_area_progress, f'{label}: {_progress_message(value)}.')
                if changed_stage:
                    message = f'{label}: {_progress_message(value)}.'
                    report(area, 'running', message)
                    activity.observe('COLLECTOR_STAGE', message, 'running')

            for attempt in range(1, config['tentativas'] + 1):
                capture_metrics.begin_attempt()
                v2_result = None
                documents = []
                check_cancelled()
                last_progress_value = None
                collection_complete = mode == 'somente_montagem'
                report(area, 'running', f'{label}: tentativa {attempt} de {config["tentativas"]}.')
                update_progress(area, highest_area_progress, f'{label}: iniciando tentativa {attempt} de {config["tentativas"]}.')
                output = work_root / 'dados' / 'execucoes' / folder
                previous = {p.name: (p.stat().st_mtime_ns, p.stat().st_size) for p in output.glob('*.docx')}
                process_started_ns = time.time_ns()
                progress_file = work_root / 'runtime' / f'progress-{uuid4().hex}.json'
                collection_marker = Path(str(progress_file) + '.collected')
                desktop_marker = Path(str(progress_file) + '.desktop-released')
                detail_file = progress_file.with_suffix('.events.jsonl')
                detail_offset = 0
                activity = CollectionActivity(lambda state, message: report(area, state, message))
                def drain_details():
                    nonlocal detail_offset
                    detail_offset = _drain_details(detail_file, detail_offset, report, area, capture_metrics, activity, publish_area_progress)
                    if area == 'windows' and desktop_marker.is_file():
                        if not desktop_released.is_set():
                            report(area, 'running', f'{label}: etapa visual encerrada; consulta XLSX em segundo plano. O resultado das capturas ainda será validado.')
                        desktop_released.set()
                progress_file.parent.mkdir(parents=True, exist_ok=True)
                attempt_env = dict(child_env)
                attempt_env['SENTINEL_ACCESS_REVIEW_HOME'] = str(work_root.resolve())
                attempt_env['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE'] = str(progress_file)
                if area != 'windows':
                    # O diretório da coleta não contém o manifesto de referências ao cofre.
                    attempt_env['SENTINEL_ACCESS_REVIEW_CREDENTIAL_MANIFEST'] = str(
                        root.resolve() / 'credentials' / 'credentials.json')
                if area == 'windows' and windows_servers is not None:
                    attempt_env['SENTINEL_ACCESS_REVIEW_SERVERS'] = json.dumps(windows_servers)
                command = ['powershell.exe', '-NoLogo', '-NoProfile']
                if area != 'windows':
                    command += ['-NonInteractive', '-ExecutionPolicy', 'Bypass']
                command += ['-File', str(CODE_ROOT / 'execute.ps1'), '-Area', area]
                if mode == 'somente_montagem':
                    command.append('-SomenteMontagem')
                if area == 'windows':
                    command += ['-SaidaAD', windows_output]
                capture_output = area != 'windows'
                output_capture = None
                diagnostic = None
                diagnostic_file = None
                returncode = None
                try:
                    if capture_output:
                        logging.getLogger(__name__).info(
                            'review=%s area=%s stage=subprocess_starting attempt=%s python=%s cwd=%s collection_home=%s',
                            execution_id, area, attempt, sys.executable, root, work_root)
                    process_options = dict(cwd=str(root), env=attempt_env, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
                                           stderr=subprocess.PIPE if capture_output else subprocess.DEVNULL)
                    if area == 'windows' and mode == 'completa' and os.name == 'nt':
                        process_options = dict(cwd=str(root), env=attempt_env, creationflags=subprocess.CREATE_NEW_CONSOLE)
                    isolated_ad = area == 'windows' and mode == 'completa' and popen_factory is subprocess.Popen
                    process = start_ad_service_process(command, **process_options) if isolated_ad else popen_factory(command, **process_options)
                    if capture_output:
                        output_capture = CollectorOutput(process)
                    guard = None
                    try:
                        if popen_factory is subprocess.Popen:
                            guard = ProcessGuard(process)
                        if isolated_ad:
                            process.resume()
                        try:
                            returncode = _wait_with_progress(
                                process, config['timeout_seconds'], progress_file, publish_area_progress, drain_details,
                                lambda: abort_batch.is_set() or bool(cancel_file and cancel_file.exists()),
                                heartbeat=activity.tick
                            )
                        except subprocess.TimeoutExpired:
                            error_code = 'COLLECTION_TIMEOUT'
                            _terminate_tree(process)
                            friendly = ('O tempo limite desta etapa foi atingido e a automação foi encerrada com segurança. '
                                        'Confirme se o sistema respondeu e tente novamente.')
                            if last_progress_value:
                                friendly += f' Etapa em andamento: {_progress_message(last_progress_value)}.'
                            returncode = -1
                    except OSError:
                        _terminate_tree(process)
                        raise
                    finally:
                        if guard:
                            guard.close()
                        if output_capture:
                            diagnostic = output_capture.finish(returncode)
                            if error_code == 'COLLECTION_TIMEOUT':
                                diagnostic['code'] = error_code
                            stage = last_progress_value.get('stage') if last_progress_value else 'preparing'
                            diagnostic['stage'] = stage if stage in PROGRESS_MESSAGES else 'unknown'
                            diagnostic['elapsed_seconds'] = round((time.time_ns() - process_started_ns) / 1e9, 3)
                            diagnostic_file = _record_collector_diagnostic(
                                root, work_root, execution_id, area, attempt, diagnostic)
                        if getattr(process, 'context_path', None):
                            process.close()
                            process.context_path.unlink(missing_ok=True)
                        detail_offset = _drain_details(detail_file, detail_offset, report, area, capture_metrics)
                        capture_metrics.close()
                        detail_file.unlink(missing_ok=True)
                        progress_file.unlink(missing_ok=True)
                    collection_complete = mode == 'somente_montagem' or collection_marker.is_file() or desktop_marker.is_file()
                    collection_marker.unlink(missing_ok=True)
                    desktop_marker.unlink(missing_ok=True)
                    documents = [p for p in output.glob('*.docx') if previous.get(p.name) != (p.stat().st_mtime_ns, p.stat().st_size)]
                    if area == 'windows':
                        if (output / 'Resultado-AD-V2.json').is_file():
                            try:
                                documents, v2_result = ad_v2_documents(work_root, process_started_ns)
                                if mode == 'somente_montagem':
                                    suffixes = {path.suffix for path in documents}
                                    area_output = 'ambos' if suffixes == {'.docx', '.xlsx'} else 'evidencias' if suffixes == {'.docx'} else 'xlsx'
                            except (OSError, ValueError, KeyError, TypeError):
                                documents = []
                        elif mode == 'somente_montagem':
                            documents = [p for p in documents if p.name.endswith('Teste Completo.docx')]
                            spreadsheet = output / 'Usuarios AD - Ativos.xlsx'
                            if spreadsheet.is_file():
                                documents.append(spreadsheet)
                        else:
                            documents = []
                    if returncode == 0:
                        collection_complete = area != 'windows' or bool(v2_result) or mode == 'somente_montagem'
                        publish_area_progress({'stage': 'assembled', 'percent': 97})
                        ok = bool(documents) and all(validate(p)['valido'] for p in documents)
                        if area == 'windows':
                            expected = {'evidencias': {'.docx'}, 'xlsx': {'.xlsx'}, 'ambos': {'.docx', '.xlsx'}}[area_output]
                            ok = ok and {p.suffix for p in documents} == expected
                            if v2_result:
                                ok = ok and ad_v2_success(v2_result.get('Estado'), area_output)
                        friendly = ('' if ok else
                                    'O documento foi criado, mas não passou pela validação. Use “Gerar novamente” se as evidências ainda estiverem disponíveis.')
                    elif not friendly:
                        friendly = (_windows_failure_message(work_root, process_started_ns, bool(documents))
                                    if area == 'windows' and mode == 'completa' else _failure_message(area, mode))
                        if last_progress_value:
                            friendly += f' Etapa em andamento quando ocorreu a falha: {_progress_message(last_progress_value)}.'
                        if diagnostic and diagnostic['code'] != 'COLLECTION_FAILED':
                            error_code = diagnostic['code']
                            friendly = MESSAGES.get(error_code, friendly)
                            if last_progress_value:
                                friendly += f' Etapa: {_progress_message(last_progress_value)}.'
                        if diagnostic_file:
                            friendly += f' Diagnóstico técnico: {diagnostic_file}.'
                except OSError as exc:
                    error_code = getattr(exc, 'code', failure_code(type(exc).__name__))
                    logging.getLogger(__name__).warning('review=%s area=%s stage=launch code=%s exception_type=%s winerror=%s',
                        execution_id, area, error_code, type(exc).__name__, getattr(exc, 'winerror', None))
                    progress_file.unlink(missing_ok=True)
                    friendly = MESSAGES.get(error_code, MESSAGES['COLLECTION_FAILED'])
                    if capture_output and output_capture is None:
                        diagnostic = launch_failure(exc)
                        error_code = diagnostic['code']
                        diagnostic_file = _record_collector_diagnostic(
                            root, work_root, execution_id, area, attempt, diagnostic)
                        friendly = MESSAGES.get(error_code, MESSAGES['COLLECTION_FAILED'])
                        if diagnostic_file:
                            friendly += f' Diagnóstico técnico: {diagnostic_file}.'
                if friendly.startswith('['):
                    reported_code = friendly[1:].split(']', 1)[0]
                    if reported_code in MESSAGES:
                        error_code = reported_code
                if ok:
                    break
                if collection_complete:
                    if v2_result and (v2_result.get('FalhasColeta') or v2_result.get('ControlesComFalha')):
                        report(area, 'warning', f'{label}: coleta processada com pendências. Evidências preservadas, sem repetir capturas.')
                    else:
                        report(area, 'warning', f'{label}: coleta concluida; falha posterior na montagem/finalizacao. Evidencias preservadas, sem repetir capturas.')
                    break
                if v2_result:
                    friendly = _windows_failure_message(work_root, process_started_ns, bool(documents))
                    report(area, 'warning', friendly)
                    break
                if last_progress_value and last_progress_value['stage'] == 'windows_aborted':
                    report(area, 'failed', 'Servidores Windows: cinco regionais consecutivas falharam. Revisão AD encerrada; seguindo para a próxima área.')
                    break
                display_failure = friendly if friendly.startswith(f'[{error_code}]') else f'[{error_code}] {friendly}'
                report(area, 'retry' if attempt < config['tentativas'] else 'failed', f'{label}: {display_failure}')
                if attempt < config['tentativas']:
                    for _ in range(config['intervalo_segundos']):
                        check_cancelled()
                        time.sleep(1)
            if v2_result and area == 'windows':
                local = v2_result.get('ResumoServidoresLocais')
                if local:
                    report(area, 'warning' if local['avisos'] else 'completed', f"Servidores locais: {local['consultados']}/{local['total']} consultados; {local['avisos']} aviso(s).")
                    comparison = local.get('comparacao') or {}
                    if comparison.get('PossuiReferencia'):
                        for field, label_change in (('Adicionados', 'adicionado'), ('Removidos', 'removido')):
                            for name in comparison.get(field, []):
                                report(area, 'warning', f'Inventário: servidor {label_change}: {name}.')
                    for failure in v2_result.get('FalhasColeta', []):
                        if failure.get('Etapa') in {'GPO_SERVIDORES', 'WINRM_SERVIDORES', 'INVENTARIO_LOCAL'}:
                            sid = f" | SID: {failure['SID']}" if failure.get('SID') else ''
                            code = failure_code(failure['Codigo'])
                            logging.getLogger(__name__).warning('review=%s area=%s stage=%s target=%s source_code=%s code=%s',
                                execution_id, area, failure.get('Etapa'), failure['Alvo'], failure['Codigo'], code)
                            report(area, 'warning', f"Servidores locais: {failure['Alvo']} — [{code}] {MESSAGES[code]}{sid}")
            row = {'id': area, 'nome': label, 'status': 'OK' if ok else 'FALHA', 'tentativas': attempt,
                   'inicio': started_at, 'fim': datetime.now(timezone.utc).isoformat()}
            row['failure_stage'] = None if ok else ('document' if collection_complete else 'collection')
            if not ok and v2_result and (v2_result.get('FalhasColeta') or v2_result.get('ControlesComFalha')):
                row['failure_stage'] = 'collection'
            row['metrics'] = capture_metrics.close() if mode == 'completa' else None
            if not ok and collection_complete:
                try:
                    preserve_evidence(root, execution_id, area, source_root=work_root)
                except (OSError, ValueError):
                    report(area, 'warning', f'{label}: evidências incompletas; nova geração indisponível.')
            if not ok:
                logging.getLogger(__name__).warning('review=%s area=%s code=%s failure_stage=%s detail=%s',
                    execution_id, area, error_code, row['failure_stage'], friendly)
                row['erro_amigavel'] = _failure_summary(friendly)
                row['codigo_erro'] = error_code
            rows.append(row)
            if ok:
                with callback_lock:
                    approve_documents(root, area, documents, execution_id, source_root=work_root,
                                      attribution=attribution, created_at=created_at)
                    batch_documents.extend(documents)
                report(area, 'completed', f'{label}: documento validado e revisão concluída.')
            elif area == 'windows' and v2_result and documents:
                # Publica as justificativas das falhas sem marcar a revisão como aprovada.
                with callback_lock:
                    approve_documents(root, area, documents, execution_id, source_root=work_root,
                                      attribution=attribution, created_at=created_at)
                row['partial_documents_valid'] = bool(
                    row['failure_stage'] == 'collection'
                    and not v2_result.get('Falhas')
                    and {p.suffix for p in documents} == {'evidencias': {'.docx'}, 'xlsx': {'.xlsx'}, 'ambos': {'.docx', '.xlsx'}}[area_output]
                    and all(validate(document)['valido'] for document in documents)
                )
                report(area, 'warning', f'{label}: relatório com pendências disponível; revisão não aprovada.')
            update_progress(area, 100, f'{label}: processamento encerrado.')

        if mode == 'completa' and windows_output == 'ambos' and 'windows' in selected and len(selected) > 1:
            # So a consulta sem GUI continua paralela; nunca dois coletores disputando a tela.
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='access-review-ad')
            windows_job = pool.submit(run_area, 'windows')
            while not desktop_released.wait(.1):
                check_cancelled()
                if windows_job.done():
                    windows_job.result()
                    break
            for area in selected:
                if area != 'windows':
                    run_area(area)
            windows_job.result()
        else:
            for area in selected:
                run_area(area)
        rows.sort(key=lambda row: selected.index(row['id']))
        success = all(row['status'] == 'OK' for row in rows)
        check_cancelled()
        if success:
            success = bool(batch_documents) and all(validate(document)['valido'] for document in batch_documents)
            if not success:
                for row in rows:
                    row.update(status='FALHA', failure_stage='document', erro_amigavel='A conferência final do lote falhou. Os prints foram preservados.')
                report(selected[-1], 'failed', 'A conferência final dos documentos falhou; nenhum print foi removido.')
        if success and config.get('remover_prints_apos_validacao', True):
            for area in selected:
                label, folder = AREAS[area]
                cleanup_root = root / 'runtime' / 'regeneracao' / execution_id / area if source_execution_id else collection_root
                evidence = (cleanup_root / 'dados' / 'evidencias' / folder).resolve()
                if area == 'windows' and (cleanup_root / 'dados/execucoes/ServidoresWindows/Resultado-AD-V2.json').is_file():
                    from .ad_v2 import evidence_files
                    for picture in evidence_files(cleanup_root):
                        if picture.suffix == '.png':
                            picture.unlink()
                            removed += 1
                for picture in evidence.rglob('*.png') if evidence.is_relative_to(root.resolve()) and evidence.exists() else []:
                    resolved = picture.resolve()
                    if resolved.is_relative_to(evidence):
                        try:
                            resolved.unlink()
                            removed += 1
                        except OSError:
                            report(area, 'warning', f'{label}: alguns prints nao puderam ser removidos.')
                if source_execution_id:
                    try:
                        clear_recovery_pngs(root, source_execution_id, area)
                    except OSError:
                        report(area, 'warning', f'{label}: não foi possível limpar todos os prints de recuperação.')
        outcome = classify(rows)
        has_warnings = outcome == 'warning'
        now = datetime.now(timezone.utc).isoformat()
        payload = {'execucao_id': execution_id or str(uuid4()), 'origem': 'automacao-auditoria',
                   'source_execution_id': source_execution_id,
                   'titulo': 'Revisão de Acessos concluída com alertas' if has_warnings else ('Revisao de Acessos concluida' if success else 'Revisao de Acessos com falhas'),
                   'mensagem': f'{len(rows)} area(s) processada(s).', 'status': 'SUCESSO' if success else 'FALHA',
                   'severidade': 'informacao' if success else ('aviso' if has_warnings else 'critico'), 'data': now,
                   'resumo': {'executado_em': now, 'somente_montagem': mode == 'somente_montagem',
                              'windows_output': windows_output,
                              'attribution': attribution,
                              'navegador_compartilhado': False, 'documentos_validos': success,
                              'prints_removidos': removed, 'auditorias': rows}}
        store_audit_execution(payload, path=root / 'executions.sqlite3')
        failed_labels = [row['nome'] for row in rows if row['status'] != 'OK']
        if standalone:
            shared_job.update(status='completed' if success or has_warnings else 'failed', percent=100,
                              message='Revisão concluída com alertas; revisão não aprovada.' if has_warnings else ('Revisão concluída.' if success else f"[COLLECTION_FAILED] {MESSAGES['COLLECTION_FAILED']}"))
            shared_job['meta']['outcome'] = outcome
        return {'success': success, 'outcome': outcome, 'mode': mode, 'audits': selected, 'execution_id': payload['execucao_id'],
                'message': ('Revisão concluída com alertas; documentos disponíveis, revisão não aprovada.' if has_warnings else 'Revisão concluída.' if success else
                            f"Não foi possível concluir: {', '.join(failed_labels)}. Consulte a orientação exibida na etapa.")}
    finally:
        abort_batch.set()
        try:
            from .storage import sync_inventory
            sync_inventory(root,collection_root)
        except (OSError,ValueError):
            logging.getLogger(__name__).warning('review=%s code=INVENTORY_REFERENCE_SAVE_FAILED',execution_id)
        if pool:
            pool.shutdown(wait=True)
        try:
            if standalone:
                if shared_job['status'] == 'running':
                    shared_job.update(status='failed', message=f"[REVIEW_INTERNAL] {MESSAGES['REVIEW_INTERNAL']}")
                shared_job['updated_at'] = time.time()
                shared_job['meta']['execution_finished_at'] = time.time()
                store.save(shared_job)
        finally:
            lock.release()
