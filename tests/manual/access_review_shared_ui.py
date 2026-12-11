"""Teste headless do template real em duas sessões de navegador, sem servidor operacional."""
import json
from pathlib import Path
import time
from jinja2 import Environment, DictLoader
from playwright.sync_api import sync_playwright, expect


def main():
    root = Path(__file__).resolve().parents[2]
    base = '<html><head><meta charset="utf-8">{% block extra_css %}{% endblock %}</head><body><script>window.bootstrap={Modal:{getOrCreateInstance:()=>({show(){}})}};</script>{% block content %}{% endblock %}{% block extra_js %}{% endblock %}</body></html>'
    template = (root / 'templates/revisao_acessos.html').read_text(encoding='utf-8')
    env = Environment(loader=DictLoader({'base.html':base, 'page.html':template}), autoescape=True)
    capabilities = {area:{'completa':{'available':True,'diagnostics':[]}} for area in ('windows','linux','admanager','firewalls')}
    html = env.get_template('page.html').render(runner={'available':True,'message':'Pronto'}, access_review_capabilities=capabilities)
    current = {'id':'synthetic-monthly', 'status':'running', 'percent':35, 'message':'Capturando evidências', 'detail':'',
               'meta':{'audits':['windows'], 'mode':'completa', 'windows_output':'ambos', 'requested_by':'Sentinel',
                       'trigger':'monthly', 'execution_started_at':time.time()-80, 'events':[]}}
    state = {'active':None, 'reachable':True}
    errors = []
    posts = []
    held_routes = []
    def route_handler(route):
        path = route.request.url.split('sentinel.test',1)[-1]
        if path == '/':
            route.fulfill(content_type='text/html; charset=utf-8', body=html)
            return
        if path == '/api/revisao-acessos/active':
            if state.get('hang'):
                held_routes.append(route)
                return  # Servidor aceitou a conexão, mas não envia resposta.
            route.fulfill(status=200 if state['reachable'] else 503, content_type='application/json',
                          body=json.dumps({'success':state['reachable'], 'job':state['active'],
                                           'manual_policy':state.get('manual_policy',{'blocked':False})}))
            return
        if path.startswith('/api/background-jobs/'):
            data = {'success':True, 'job':current}
        elif path.endswith('/logs'):
            data = {'success':True, 'logs':[]}
        elif path.endswith('/documents'):
            data = {'success':True, 'executions':[]}
        elif route.request.method == 'POST':
            posts.append(path)
            data = {'success':False,'code':'REVIEW_BUSY'}
            route.fulfill(status=409, content_type='application/json', body=json.dumps(data))
            return
        else:
            data = {'success':True}
        route.fulfill(content_type='application/json',body=json.dumps(data))
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        try:
            contexts = [browser.new_context() for _ in range(2)]
            pages = []
            for context in contexts:
                context.route('**/*', route_handler)
                page = context.new_page()
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto('https://sentinel.test/')
                pages.append(page)
            # Usa o botão real, independentemente do nome usado no template.
            button_id = pages[0].evaluate("document.querySelector('.execution-actions button:not(#stopExecution)').id")
            run = lambda page: page.locator('#'+button_id)
            for page in pages:
                expect(run(page)).to_be_enabled()
            state['active'] = current
            for page in pages:
                expect(page.locator('#executionRequester')).to_contain_text('Sentinel', timeout=7000)
                expect(page.locator('#progressPercent')).to_have_text('35%')
                expect(run(page)).to_be_disabled()
            rejected = pages[1].evaluate("async () => { const r = await fetch('/api/revisao-acessos/executions', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}); return {status:r.status, body:await r.json()}; }")
            assert rejected == {'status':409, 'body':{'success':False, 'code':'REVIEW_BUSY'}}, rejected
            # Visitante novo descobre a execução sem localStorage nem solicitação própria.
            pages[1].reload()
            expect(pages[1].locator('#executionRequester')).to_contain_text('Sentinel')
            current['meta'].update(requested_by='<solicitante>', trigger='manual')
            current['percent'] = 70
            for page in pages:
                expect(page.locator('#executionRequester')).to_have_text('Solicitante: <solicitante>', timeout=7000)
                expect(page.locator('#progressPercent')).to_have_text('70%')
                assert page.locator('#executionRequester solicitante').count() == 0
            current.update(status='completed', percent=100, message='Concluído com alertas; revisão não aprovada.')
            current['meta']['outcome'] = 'warning'
            state['active'] = None
            for page in pages:
                expect(run(page)).to_be_enabled(timeout=7000)
                expect(page.locator('#executionBadge')).to_have_text('Concluído com alertas')
            current.update(id='synthetic-failure', status='running', percent=10)
            current['meta'].pop('outcome')
            state['active'] = current
            for page in pages:
                expect(run(page)).to_be_disabled(timeout=7000)
            current.update(status='failed', message='Falha sintética na coleta.')
            state['active'] = None
            for page in pages:
                expect(page.locator('#executionBadge')).to_have_text('Falha', timeout=7000)
                expect(run(page)).to_be_enabled()
            for outcome, label in [('cancelled','Cancelada'),('interrupted','Interrompida')]:
                current.update(id='synthetic-'+outcome, status='running', percent=15)
                current['meta'].pop('outcome', None)
                state['active'] = current
                for page in pages:
                    expect(run(page)).to_be_disabled(timeout=7000)
                current.update(status='failed', message=label)
                current['meta']['outcome'] = outcome
                state['active'] = None
                for page in pages:
                    expect(page.locator('#executionBadge')).to_have_text(label, timeout=7000)
                    assert 'is-stopped' in page.locator('#progressBar').get_attribute('class')
                    assert 'is-failed' not in page.locator('#progressBar').get_attribute('class')
                    expect(run(page)).to_be_enabled()
            state['reachable'] = False
            for page in pages:
                expect(run(page)).to_be_disabled(timeout=7000)
            state['reachable'] = True
            for page in pages:
                expect(run(page)).to_be_enabled(timeout=7000)
            state['manual_policy']={'blocked':True,'message':'Revisão mensal às 06h: pedidos manuais bloqueados desde 04h30.'}
            for page in pages:
                expect(run(page)).to_be_disabled(timeout=7000)
                expect(page.locator('#statusSummary')).to_contain_text('04h30')
            state['manual_policy']={'blocked':False}
            for page in pages:
                expect(run(page)).to_be_enabled(timeout=7000)
            state['hang'] = True
            for page in pages:
                expect(run(page)).to_be_disabled(timeout=22000)
            state['hang'] = False
            for held in held_routes:
                held.fulfill(status=503, content_type='application/json', body='{}')
            held_routes.clear()
            for page in pages:
                expect(run(page)).to_be_enabled(timeout=7000)
            assert posts == ['/api/revisao-acessos/executions'], posts
            assert not errors, errors
            print('PASS: duas sessões, progresso, autoria, recarga, bloqueio/409, alertas, falhas, cancelamento, interrupção, backend sem resposta, reconexão e escape; backend simulado.')
        finally:
            browser.close()


if __name__ == '__main__':
    main()
