"""Página mínima de homologação: template real, persistência e executor Automate reais."""
import argparse
from datetime import datetime
import getpass
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import time
from uuid import UUID, uuid4

import psutil
from flask import Flask, jsonify, render_template, request, send_file
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

from .attribution import manual_attribution
from .automate import configuration, dispatch
from .documents import build_documents_zip, list_document_executions
from .errors import MESSAGES, ReviewBusyError, exception_code
from .integrated_test import artifacts
from .persistence import JobStore, public_job
from .rigel_test import prepare, verify_package
from .runner import cancellation_path
from .settings import PROJECT_ROOT

BASE = '''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<title>Sentinel — teste integrado</title>
<style>body{font-family:Segoe UI,Arial;margin:20px;background:#edf2f5}.d-none{display:none!important}.btn,button{padding:8px;margin:3px;cursor:pointer}button:disabled{opacity:.5}.row{display:flex;flex-wrap:wrap;gap:10px}.col,.col-md-6,.col-lg-6{flex:1}.modal:not(.show){display:none}.modal.show{position:fixed;inset:5%;background:white;overflow:auto;padding:20px;z-index:9999}.table{width:100%}.qa{background:#fff3cd;padding:12px;margin-bottom:15px}</style>
{% block extra_css %}{% endblock %}</head><body>
<div class="qa"><b>HOMOLOGAÇÃO — coleta REAL via Power Automate, somente C:\\testes.</b><br>
Solicitante: {{ actor }} (conta Windows que iniciou este painel). Acesso apenas local;
este teste não valida o login corporativo do Sentinel.</div>
<script>
const originalFetch=window.fetch.bind(window);
window.fetch=(input,options={})=>{const url=new URL(typeof input==='string'?input:input.url,location.href);
if(url.origin===location.origin && (options.method||'GET').toUpperCase()==='POST'){
options={...options,headers:new Headers(options.headers||{})};options.headers.set('X-Sentinel-Test',{{ token|tojson }});}
return originalFetch(input,options);};
window.bootstrap={Modal:{getOrCreateInstance:(element)=>({show:()=>element.classList.add('show'),hide:()=>element.classList.remove('show')})}};
document.addEventListener('click',e=>{if(e.target.closest('[data-bs-dismiss="modal"]'))e.target.closest('.modal')?.classList.remove('show')});
</script>{% block content %}{% endblock %}{% block extra_js %}{% endblock %}</body></html>'''


def execute_job(root, identifier):
    """Só despacha uma reserva existente; a coleta continua no PAD configurado."""
    data = root / 'instance/access_review'
    store = JobStore(data)
    folder = root / 'resultados-teste' / ('front-' + identifier)
    folder.mkdir(parents=True, exist_ok=True)
    result = {'execution_id': identifier, 'started_at': datetime.now().astimezone().isoformat(),
              'production_modified': False, 'mouse_enabled': False}
    since_ns = time.time_ns()
    handler = logging.FileHandler(folder / 'Log-Tecnico.log', encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    logger = logging.getLogger('services.access_review_v1')
    previous = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    def progress(percent, message):
        current = store.get(identifier)
        current.update(percent=percent, message=message, updated_at=time.time())
        store.save(current)
    try:
        result['author'] = store.get(identifier)['meta']['attribution']['requester']
        result['collection'] = dispatch(identifier, data, progress,
            lambda: cancellation_path(data, identifier).exists(), request_consent=False)
        result['outcome'] = result['collection'].get('outcome', 'failed')
        if result['outcome'] in ('success', 'warning'):
            result['artifacts'] = artifacts(data, identifier, since_ns, author=result['author'])
            checked = result['artifacts']
            current = store.get(identifier)
            result['technical_checks_passed'] = bool(checked['footer_author_matches'] and checked['footer_collection_time']
                and checked['both_documents_present'] and checked['captures_present']
                and current['meta']['attribution'] == manual_attribution(result['author']))
        result['success'] = result.get('technical_checks_passed', False) and result['outcome'] == 'success'
    except Exception as exc:
        code = exception_code(exc)
        result.update(success=False, outcome='cancelled' if code == 'REVIEW_CANCELLED' else 'failed',
                      code=code, exception_type=type(exc).__name__)
        import traceback
        logger.error('front-test execution=%s code=%s exception_type=%s winerror=%s sqlite_name=%s location=%s',
            identifier, code, type(exc).__name__, getattr(exc, 'winerror', None), getattr(exc, 'sqlite_errorname', None),
            [(Path(frame.filename).name, frame.name, frame.lineno) for frame in traceback.extract_tb(exc.__traceback__)])
        current = store.get(identifier)
        if current and current['status'] == 'running':
            if current['meta'].get('_automate'):
                # Resultado HTTP incerto nunca libera a reserva automaticamente.
                result['reservation_preserved'] = True
                current['message'] = f'[{code}] {MESSAGES.get(code, MESSAGES["REVIEW_INTERNAL"])}'
            else:
                current.update(status='failed', message=f'[{code}] {MESSAGES.get(code, MESSAGES["REVIEW_INTERNAL"])}')
                current['meta'].update(outcome=result['outcome'], execution_finished_at=time.time())
            store.save(current)
    finally:
        result['finished_at'] = datetime.now().astimezone().isoformat()
        (folder / 'Resultado-Front.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        logger.removeHandler(handler)
        logger.setLevel(previous)
        handler.close()


def create_app(root, actor, *, starter=None, preflight=configuration):
    root = Path(root).resolve()
    data = root / 'instance/access_review'
    store = JobStore(data)
    token = secrets.token_urlsafe(32)
    actor = manual_attribution(actor)['requester']
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 8192
    app.jinja_loader = ChoiceLoader([DictLoader({'base.html': BASE}), FileSystemLoader(root / 'templates')])

    @app.before_request
    def protect_local_test():
        if request.remote_addr not in ('127.0.0.1', '::1') or request.host != '127.0.0.1:5099':
            return jsonify(success=False, message='Painel disponível somente no endereço local do teste.'), 403
        if request.method == 'POST' and not secrets.compare_digest(request.headers.get('X-Sentinel-Test', ''), token):
            return jsonify(success=False, message='Atualize a página de teste e tente novamente.'), 403

    @app.after_request
    def headers(response):
        response.headers.update({'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY',
                                 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'})
        return response

    @app.errorhandler(Exception)
    def safe_error(exc):
        from werkzeug.exceptions import HTTPException
        if isinstance(exc, HTTPException):
            return jsonify(success=False, message='Pedido inválido ou rota indisponível.'), exc.code
        code = exception_code(exc)
        return jsonify(success=False, code=code, message=MESSAGES.get(code, MESSAGES['REVIEW_INTERNAL'])), 503

    @app.get('/')
    @app.get('/revisao-acessos')
    def index():
        capabilities = {area: {mode: {'available': area == 'windows' and mode == 'completa', 'diagnostics': []}
                              for mode in ('completa', 'somente_montagem')}
                        for area in ('windows', 'linux', 'admanager', 'firewalls')}
        return render_template('revisao_acessos.html', actor=actor, token=token,
            runner={'available': True, 'message': 'Teste integrado'}, access_review_capabilities=capabilities)

    @app.get('/api/revisao-acessos/active')
    def active():
        return jsonify(success=True, job=public_job(store.active()), manual_policy=store.manual_policy())

    @app.get('/api/background-jobs/<identifier>')
    def job(identifier):
        current = store.refresh(str(UUID(identifier)))
        if not current:
            return jsonify(success=False), 404
        return jsonify(success=True, job=public_job(current))

    @app.get('/api/revisao-acessos/windows-servers')
    def servers():
        from .server_selection import server_choices
        return jsonify(success=True, servers=server_choices(data))

    @app.post('/api/revisao-acessos/executions')
    def execute():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or set(payload) - {'mode', 'audits', 'windows_output', 'source_execution_id', 'windows_servers'}
                or payload.get('mode') != 'completa' or payload.get('audits') != ['windows']
                or payload.get('windows_output', 'ambos') != 'ambos' or payload.get('source_execution_id')):
            return jsonify(success=False, message='Neste teste, selecione somente Servidores Windows, revisão completa e ambos os documentos.'), 400
        from .server_selection import normalize_selection
        try:
            selection = normalize_selection(payload.get('windows_servers'))
        except ValueError as exc:
            return jsonify(success=False, message=str(exc)), 400
        if store.manual_policy()['blocked']:
            from .errors import MonthlyPriorityError
            priority = MonthlyPriorityError()
            return jsonify(success=False, code=priority.code, message=str(priority)), 409
        config = preflight()  # Cofre da identidade que abriu o painel; antes da reserva/HTTP.
        if actor.casefold() == config[3].casefold():
            return jsonify(success=False, message='Abra o painel pela sua conta ADM de teste, não pela conta técnica.'), 403
        identifier, now = str(uuid4()), time.time()
        current = {'id': identifier, 'kind': 'revisao_acessos', 'status': 'running', 'percent': 1,
                   'message': 'Preparando acionamento do Power Automate.', 'created_at': now, 'updated_at': now,
                   'meta': {'mode': 'completa', 'audits': ['windows'], 'windows_output': 'ambos',
                            'events': [], 'windows_servers': selection, 'attribution': manual_attribution(actor), 'execution_started_at': now,
                            '_external_process': {'pid': os.getpid(), 'created': psutil.Process().create_time()}}}
        try:
            store.claim(current)
        except ReviewBusyError as exc:
            return jsonify(success=False, code=exc.code, message=str(exc)), 409
        try:
            if starter:
                starter(root, identifier)
            else:
                threading.Thread(target=execute_job, args=(root, identifier), daemon=True).start()
        except Exception:
            current.update(status='failed', message='Não foi possível iniciar o despachante de teste.')
            store.save(current)
            raise
        return jsonify(success=True, job_id=identifier, queue_position=0), 202

    @app.post('/api/revisao-acessos/executions/<identifier>/cancel')
    def cancel(identifier):
        identifier = str(UUID(identifier))
        current = store.get(identifier)
        if not current or current['status'] not in ('running', 'queued'):
            return jsonify(success=False, message='Execução indisponível ou já encerrada.'), 409
        path = cancellation_path(data, identifier)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return jsonify(success=True, message='Interrupção solicitada.'), 202

    @app.get('/api/revisao-acessos/logs')
    def logs():
        with store.connect() as db:
            rows = db.execute("SELECT id FROM jobs WHERE state IN ('completed','failed') ORDER BY created DESC LIMIT 50").fetchall()
        items = []
        for (identifier,) in rows:
            current = public_job(store.get(identifier))
            meta = current['meta']
            finished = meta.get('execution_finished_at') or current['updated_at']
            items.append({'id': identifier, 'log_label': current['message'],
                'outcome': meta.get('outcome'),
                'severity': 'warning' if meta.get('outcome') in ('warning','cancelled','interrupted') else 'success' if current['status'] == 'completed' else 'error',
                'url': '/revisao-acessos?execucao=' + identifier, 'source_execution_id': identifier,
                'requested_by': meta['requested_by'], 'attribution': {'trigger': meta['trigger']},
                'duration_seconds': max(0, finished - current['created_at']),
                'occurred_at': datetime.fromtimestamp(finished).astimezone().isoformat(),
                'started_at': datetime.fromtimestamp(current['created_at']).astimezone().isoformat(),
                'reviews': [{'id': 'windows', 'label': 'Servidores Windows'}], 'mode': 'completa', 'windows_output': 'ambos'})
        return jsonify(success=True, logs=items)

    @app.get('/api/revisao-acessos/documents')
    def documents():
        items = list_document_executions(data)
        for item in items:
            current = public_job(store.get(item['id']))
            if current:
                item['requested_by'] = current['meta']['requested_by']
                item['attribution'] = {'trigger': current['meta']['trigger']}
        return jsonify(success=True, executions=items)

    @app.get('/api/revisao-acessos/documents.zip')
    def download():
        identifier = str(UUID(request.args.get('execution_id', '')))
        areas = request.args.getlist('area') or ['windows']
        if areas != ['windows']:
            return jsonify(success=False), 400
        archive = build_documents_zip(data, execution_id=identifier, audit_ids=areas)
        response = send_file(archive, mimetype='application/zip', as_attachment=True,
                             download_name=getattr(archive,'review_download_name',f'RevAcc_{identifier}.zip'))
        response.call_on_close(archive.close)
        return response

    return app


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    root = PROJECT_ROOT.resolve()
    if os.name != 'nt' or root != Path('C:/testes').resolve():
        raise SystemExit('Painel permitido somente em C:\\testes no Rigel.')
    verify_package(root)
    prepare(root)
    os.environ['SENTINEL_AUTOMATE_AUTH'] = 'sas'
    actor = os.environ.get('USERDOMAIN', '') + '\\' + getpass.getuser()
    configuration()
    from .maintenance import start_maintenance
    start_maintenance(root / 'instance/access_review')
    print('Abra http://127.0.0.1:5099/revisao-acessos no navegador do Rigel. Ctrl+C encerra somente o painel.', flush=True)
    print('Mantenha o painel aberto até o término. Não encerre processos ou sessões de outros usuários.', flush=True)
    create_app(root, actor).run(host='127.0.0.1', port=5099, debug=False, use_reloader=False)


if __name__ == '__main__':
    main()
