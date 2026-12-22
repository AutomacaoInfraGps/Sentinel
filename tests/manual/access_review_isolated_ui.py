"""Interface real com backend sintético em memória; não importa o servidor de produção."""
import argparse
from copy import deepcopy
from pathlib import Path
from threading import RLock, Thread
import time
from uuid import uuid4
from flask import Flask, jsonify, make_response, render_template, request
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

BASE = '''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><title>Homologação Sentinel</title>
<style>body{font-family:Segoe UI,Arial;margin:20px;background:#edf2f5}.d-none{display:none!important}.btn,button{padding:8px;margin:3px;cursor:pointer}button:disabled{cursor:not-allowed;opacity:.5}.row{display:flex;flex-wrap:wrap;gap:10px}.col,.col-md-6,.col-lg-6{flex:1}.modal:not(.show){display:none}.modal.show{position:fixed;inset:5%;background:white;overflow:auto;padding:20px;z-index:9999}.table{width:100%}.qa{background:#fff3cd;padding:12px;margin-bottom:15px}input,select{padding:5px}</style>
{% block extra_css %}{% endblock %}</head><body>
<div class="qa"><b>HOMOLOGAÇÃO ISOLADA — dados e autenticação simulados. Nenhuma coleta real.</b><br>
Perfil simulado: {{ actor }}. Abra outro perfil em janela privada.
<a href="/revisao-acessos?user=operador.a">Operador A</a> | <a href="/revisao-acessos?user=operador.b">Operador B</a><br>
{% for action,label in [('monthly','Iniciar mensal sintética'),('warning','Concluir com alertas'),('fail','Simular falha'),('offline','Backend indisponível'),('online','Reconectar')] %}
<button type="button" onclick="fetch('/qa/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'{{ action }}'})})">{{ label }}</button>
{% endfor %}</div>
<script>window.bootstrap={Modal:{getOrCreateInstance:(element)=>({show:()=>element.classList.add('show'),hide:()=>element.classList.remove('show')})}};document.addEventListener('click',e=>{if(e.target.closest('[data-bs-dismiss="modal"]'))e.target.closest('.modal')?.classList.remove('show')});</script>
{% block content %}{% endblock %}{% block extra_js %}{% endblock %}</body></html>'''


def create_app(root=None):
    root = Path(root or Path(__file__).resolve().parents[2])
    app = Flask(__name__)
    app.jinja_loader = ChoiceLoader([DictLoader({'base.html': BASE}), FileSystemLoader(root / 'templates')])
    state = {'job': None, 'online': True}
    lock = RLock()

    def active():
        return state['job'] and state['job']['status'] == 'running'

    def start(actor, payload):
        if active():
            return None
        now = time.time()
        state['job'] = {'id': str(uuid4()), 'kind': 'revisao_acessos', 'status': 'running', 'percent': 1,
                        'message': 'Coleta sintética iniciada.', 'detail': 'Nenhuma comunicação externa.',
                        'created_at': now, 'updated_at': now,
                        'meta': {'requested_by': actor, 'trigger': 'monthly' if actor == 'Sentinel' else 'manual',
                                 'execution_started_at': now, 'audits': payload.get('audits', ['windows']),
                                 'windows_output': payload.get('windows_output', 'ambos'), 'mode': 'completa', 'events': []}}
        identifier = state['job']['id']
        def advance():
            for percent in range(5, 101, 5):
                time.sleep(2)
                with lock:
                    if not active() or state['job']['id'] != identifier:
                        return
                    job = state['job']
                    job.update(percent=percent, message='Processando dados sintéticos.', updated_at=time.time())
                    if percent == 100:
                        job.update(status='completed', message='Simulação concluída.')
                        job['meta'].update(outcome='success', execution_finished_at=time.time())
        Thread(target=advance, daemon=True).start()
        return identifier

    @app.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/')
    @app.get('/revisao-acessos')
    def index():
        actor = request.args.get('user') or request.cookies.get('qa_actor') or 'operador.a'
        actor = actor if actor in ('operador.a', 'operador.b') else 'operador.a'
        capabilities = {area: {'completa': {'available': True, 'diagnostics': []}} for area in ('windows','linux','admanager','firewalls')}
        response = make_response(render_template('revisao_acessos.html', actor=actor,
            runner={'available': True, 'message': 'Simulação'}, access_review_capabilities=capabilities))
        response.set_cookie('qa_actor', actor, httponly=True, samesite='Strict')
        return response

    @app.get('/api/revisao-acessos/active')
    def get_active():
        with lock:
            if not state['online']:
                return jsonify(success=False), 503
            return jsonify(success=True, job=deepcopy(state['job']) if active() else None)

    @app.get('/api/background-jobs/<identifier>')
    def get_job(identifier):
        with lock:
            if not state['online']:
                return jsonify(success=False), 503
            if not state['job'] or state['job']['id'] != identifier:
                return jsonify(success=False), 404
            return jsonify(success=True, job=deepcopy(state['job']))

    @app.post('/api/revisao-acessos/executions')
    def execute():
        with lock:
            if not state['online']:
                return jsonify(success=False), 503
            actor = request.cookies.get('qa_actor', 'operador.a')
            identifier = start(actor, request.get_json(silent=True) or {})
            if identifier is None:
                return jsonify(success=False, code='REVIEW_BUSY', message='Já existe uma revisão em andamento.'), 409
            return jsonify(success=True, job_id=identifier), 202

    @app.post('/api/revisao-acessos/executions/<identifier>/cancel')
    def cancel(identifier):
        with lock:
            if not active() or state['job']['id'] != identifier:
                return jsonify(success=False), 409
            state['job'].update(status='failed', message='Simulação cancelada.')
            return jsonify(success=True), 202

    @app.get('/api/revisao-acessos/logs')
    def logs():
        return jsonify(success=True, logs=[])

    @app.get('/api/revisao-acessos/documents')
    def documents():
        return jsonify(success=True, executions=[])

    @app.post('/qa/control')
    def control():
        action = (request.get_json(silent=True) or {}).get('action')
        with lock:
            if action in ('offline', 'online'):
                state['online'] = action == 'online'
            elif action == 'monthly':
                start('Sentinel', {'audits': ['windows']})
            elif action in ('warning', 'fail') and active():
                job = state['job']
                job.update(status='completed' if action == 'warning' else 'failed', percent=100,
                           message='Concluído com alertas; revisão não aprovada.' if action == 'warning' else '[COLLECTION_FAILED] Falha sintética.')
                job['meta'].update(outcome='warning' if action == 'warning' else 'failed', execution_finished_at=time.time())
            else:
                return jsonify(success=False), 409
        return jsonify(success=True)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=5099)
    args = parser.parse_args()
    print(f'Interface isolada: http://127.0.0.1:{args.port}/revisao-acessos', flush=True)
    create_app().run(host='127.0.0.1', port=args.port, debug=False, use_reloader=False)


if __name__ == '__main__':
    main()
