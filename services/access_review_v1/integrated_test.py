"""Roteiro 1: uma coleta de homologação via nuvem, com relatório consolidado."""
import argparse
from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import time
from uuid import uuid4
import psutil
from . import ad_v2
from .attribution import monthly_attribution
from .automate import configuration, dispatch
from .errors import ReviewBusyError, exception_code
from .outcomes import exit_code
from .persistence import JobStore
from .rigel_test import prepare, verify_package
from .runner import cancellation_path
from .settings import PROJECT_ROOT
from .windows_sessions import WindowsSessions


def own_sessions(provider, account):
    return [{'id': s.id, 'state': s.state, 'logon': s.logon} for s in provider.sessions()
            if s.account.casefold() == account.casefold()]


def artifacts(root, execution_id, since_ns, *, author='Sentinel'):
    """Confere somente artefatos desta execução; nunca lê o cofre ou arquivos de produção."""
    from .storage import execution_home
    from .documents import published_document
    home = execution_home(root, execution_id)
    documents, pointer = ad_v2.final_documents(home, since_ns)
    source = ad_v2.collection_source(home)
    report = json.loads(source.read_text(encoding='utf-8-sig'))
    controls = report.get('Controles') or []
    if isinstance(controls, dict):
        controls = [controls]
    captures = {}
    for control in controls:
        control_captures = control.get('Capturas') or []
        if isinstance(control_captures, dict):
            control_captures = [control_captures]
        for capture in control_captures:
            path = (source.parent / 'evidencias' / capture['Arquivo']).resolve()
            if not path.is_relative_to((source.parent / 'evidencias').resolve()):
                raise ValueError('Captura fora da pasta de evidências.')
            expected = capture['SHA256'].lower()
            if path in captures and captures[path] != expected:
                raise ValueError('Hashes conflitantes para a mesma captura.')
            captures[path] = expected
    from PIL import Image
    checked = 0
    for path, expected in captures.items():
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError('Captura alterada.')
        with Image.open(path) as picture:
            if picture.format != 'PNG':
                raise ValueError('Formato da captura divergente.')
            picture.verify()
        checked += 1
    footer_author = False
    footer_time = False
    footer_author_matches = False
    for document in documents:
        if hashlib.sha256(document.read_bytes()).digest() != hashlib.sha256(published_document(root,execution_id,'windows',document.name).read_bytes()).digest():
            raise ValueError('Documento publicado divergente.')
        if document.suffix == '.docx':
            from zipfile import ZipFile
            from xml.etree import ElementTree as E
            with ZipFile(document) as package:
                footers = [name for name in package.namelist() if name.startswith('word/footer') and name.endswith('.xml')]
                text = ' '.join(''.join(E.fromstring(package.read(name)).itertext()) for name in footers)
            meta = report.get('Execucao') or {}
            timestamp = meta.get('InicioConsultas') or meta.get('Inicio')
            expected = ad_v2.generator().date_text(timestamp) if timestamp else None
            footer_author = 'Gerado por Sentinel - ' in text
            footer_author_matches = f'Gerado por {author} - ' in text
            footer_time = bool(expected and expected in text)
    return {'documents_valid': {p.suffix: True for p in documents}, 'pngs_checked': checked,
            'footer_author_sentinel': footer_author, 'footer_collection_time': footer_time,
            'footer_author_matches': footer_author_matches,
            'captures_present': checked > 0,
            'both_documents_present': {p.suffix for p in documents} == {'.docx', '.xlsx'},
            'local_servers': pointer.get('ResumoServidoresLocais'),
            'findings': pointer.get('FalhasColeta') or [],
            'visual_review': 'PENDENTE: conferir console, barra de tarefas e relógio no DOCX/PNGs.'}


def check_busy(root):
    store = JobStore(root)
    now = time.time()
    probe = {'id': str(uuid4()), 'status': 'running', 'kind': 'revisao_acessos', 'created_at': now, 'meta': {}}
    with store.connect() as db:
        # A mesma implementação de claim é exercitada numa transação, sempre desfeita.
        db.execute('BEGIN IMMEDIATE')
        active = db.execute("SELECT id FROM jobs WHERE state IN ('queued','running') LIMIT 1").fetchone()
    if not active:
        print('SEM_EXECUCAO_ATIVA: rode este comando enquanto a coleta estiver em andamento.')
        return 1
    try:
        store.claim(probe)
    except ReviewBusyError:
        evidence = {'at': datetime.now().astimezone().isoformat(), 'blocked': True, 'code': 'REVIEW_BUSY', 'execution_id': active[0]}
        folder = Path(root).parents[1] / 'resultados-teste' / ('integrado-' + active[0])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'Concorrencia.json').write_text(json.dumps(evidence, indent=2), encoding='utf-8')
        print('CONCORRENCIA_OK: segunda solicitação recusada; nenhuma chamada HTTP ou coleta foi iniciada.')
        return 0
    # Se a coleta terminou entre a consulta e claim, a reserva de prova não pode sobrar.
    with store.connect() as db:
        db.execute('DELETE FROM jobs WHERE id=?', (probe['id'],))
    print('EXECUCAO_TERMINOU: não foi possível observar concorrência nesta tentativa.')
    return 1


def run(root, account):
    data = prepare(root)
    os.environ['SENTINEL_AUTOMATE_AUTH'] = 'sas'
    os.environ['SENTINEL_AUTOMATE_WINDOWS_ACCOUNT'] = account
    configuration()  # Leitura do cofre e formato; sem chamar o fluxo de resposta isolado.
    provider = WindowsSessions()
    before = own_sessions(provider, account)
    store = JobStore(data)
    execution_id, now = str(uuid4()), time.time()
    job = {'id': execution_id, 'kind': 'revisao_acessos', 'status': 'running', 'created_at': now,
           'updated_at': now, 'message': 'Preparando roteiro integrado.', 'percent': 1,
           'meta': {'mode': 'completa', 'audits': ['windows'], 'windows_output': 'ambos',
                    'attribution': monthly_attribution(), 'events': [], 'execution_started_at': now,
                    '_external_process': {'pid': os.getpid(), 'created': psutil.Process().create_time()}}}
    store.claim(job)
    folder = Path(root) / 'resultados-teste' / ('integrado-' + execution_id)
    folder.mkdir(parents=True, exist_ok=False)
    result = {'execution_id': execution_id, 'started_at': datetime.now().astimezone().isoformat(),
              'mouse_enabled': False, 'sessions_before': before, 'author': 'Sentinel',
              'production_modified': False}
    print('Execução:', execution_id, flush=True)
    print('Resultado:', folder, flush=True)
    print('Acompanhe aqui; não é preciso confirmar nenhuma etapa para continuar.', flush=True)
    handler = logging.FileHandler(folder / 'Log-Tecnico.log', encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    logger = logging.getLogger('services.access_review_v1')
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    last = None
    concurrency_checked = False
    def progress(percent, message):
        current = store.get(execution_id)
        current.update(percent=percent, message=message, updated_at=time.time())
        store.save(current)
        print(f'{percent}% | {message}', flush=True)
    def observe(current):
        nonlocal last, concurrency_checked
        if (not concurrency_checked and current['status'] == 'running'
                and current.get('meta', {}).get('_automate', {}).get('state') == 'executing'):
            concurrency_checked = True
            check_busy(data)
        state = (current.get('percent'), current.get('message'))
        if state != last:
            print(f'{state[0]}% | {state[1]}', flush=True)
            last = state
    since_ns = time.time_ns()
    try:
        collection = dispatch(execution_id, data, progress,
                              lambda: cancellation_path(data, execution_id).exists(),
                              observe=observe, request_consent=False)
        result['collection'] = collection
        result['outcome'] = collection.get('outcome', 'failed')
        current = store.get(execution_id)
        result['executor_started'] = current.get('meta', {}).get('_automate', {}).get('state') == 'executing'
        result['executing_session_id'] = current.get('meta', {}).get('_automate', {}).get('session_id')
        result['artifacts'] = artifacts(data, execution_id, since_ns)
        result['sessions_after'] = own_sessions(provider, account)
        result['same_session_observed'] = result['executing_session_id'] in {s['id'] for s in before}
        result['session_note'] = 'O snapshot final pode ocorrer antes de o PAD desconectar; não comprova logoff ou estado final.'
        busy_file = folder / 'Concorrencia.json'
        result['concurrency'] = json.loads(busy_file.read_text()) if busy_file.exists() else {'blocked': None, 'status': 'NAO_OBSERVADO'}
        result['technical_checks_passed'] = (result['executor_started'] and result['artifacts']['both_documents_present']
                                              and result['artifacts']['captures_present']
                                              and result['artifacts']['footer_author_sentinel']
                                              and result['artifacts']['footer_collection_time']
                                              and result['concurrency']['blocked'] is True)
        return exit_code(collection) if result['technical_checks_passed'] else 1
    except (Exception, KeyboardInterrupt) as exc:
        result.update(outcome='failed', code=exception_code(exc), exception_type=type(exc).__name__)
        current = store.get(execution_id)
        if current and current['status'] == 'running':
            if current['meta'].get('_automate'):
                cancel = cancellation_path(data, execution_id)
                cancel.parent.mkdir(parents=True, exist_ok=True)
                cancel.touch()
                result['reservation'] = 'PRESERVADA; interrupção solicitada, conferir término do executor.'
            else:
                current.update(status='failed', message='Roteiro interrompido antes do acionamento.', updated_at=time.time())
                store.save(current)
        return 1
    finally:
        worker_log = data / 'runtime' / ('automate-' + execution_id + '.log')
        if worker_log.is_file():
            try:
                import shutil
                shutil.copyfile(worker_log, folder / 'Log-Executor.log')
            except OSError:
                result['executor_log_copy'] = 'INDISPONIVEL; consultar runtime da instancia de teste.'
        result['finished_at'] = datetime.now().astimezone().isoformat()
        (folder / 'Resultado-Integrado.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        handler.close()
        print('Relatório consolidado:', folder / 'Resultado-Integrado.json', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'busy'))
    parser.add_argument('--account')
    args = parser.parse_args()
    root = PROJECT_ROOT.resolve()
    if os.name != 'nt' or root != Path('C:/testes').resolve():
        parser.exit(1, 'Roteiro permitido somente no pacote em C:\\testes. Produção não será utilizada.\n')
    try:
        verify_package(root)
        if args.action == 'busy':
            return check_busy(root / 'instance/access_review')
        if not args.account:
            parser.error('Informe --account DOMINIO\\conta da conexão PAD.')
        return run(root, args.account)
    except Exception as exc:
        print(f'[{exception_code(exc)}] Roteiro indisponível; tipo={type(exc).__name__}; winerror={getattr(exc, "winerror", None)}', flush=True)
        return exit_code({'success': False, 'code': exception_code(exc)})


if __name__ == '__main__':
    raise SystemExit(main())
