"""Smoke test da interface real com respostas sinteticas, sem iniciar o Sentinel."""
import json
from pathlib import Path
import unicodedata
from datetime import datetime, timedelta, timezone
import time
from jinja2 import Environment, DictLoader
from playwright.sync_api import sync_playwright


def main():
    root = Path(__file__).resolve().parents[2]
    template = (root / 'templates/revisao_acessos.html').read_text(encoding='utf-8')
    base = '''<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css">{% block extra_css %}{% endblock %}</head><body><script>window.bootstrap={Modal:{getOrCreateInstance:()=>({show(){}})}};</script>{% block content %}{% endblock %}{% block extra_js %}{% endblock %}</body></html>'''
    env = Environment(loader=DictLoader({'base.html': base, 'page.html': template}), autoescape=True)
    base = base.replace('</head>', '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css"><style>body{background:#eaf4f8;font-family:Arial,sans-serif;font-size:14px}.preview-sidebar{position:fixed;inset:0 auto 0 0;width:240px;background:#033342;color:white;padding:24px}main{margin-left:240px;padding:20px}@media(max-width:767px){.preview-sidebar{display:none}main{margin:0;padding:12px}}</style></head>')
    base = base.replace('{% block content %}{% endblock %}', '<aside class="preview-sidebar">SENTINEL<hr>Regionais<hr>Infraestrutura<hr>Backup<hr>Executar<hr>Revisão de Acessos</aside><main>{% block content %}{% endblock %}</main>')
    env.loader.mapping['base.html'] = base
    env.loader.mapping['base.html'] = base.replace('</head>', '<link rel="stylesheet" href="/static/theme/theme.css"><script src="/static/theme/theme.js"></script></head>')
    capabilities = {area: {'completa': {'available': True, 'diagnostics': []}} for area in ('windows','linux','admanager','firewalls')}
    for area in ('linux', 'admanager'):
        capabilities[area]['completa']['diagnostics'].append({
            'code': 'model_missing', 'area': area, 'message': 'Modelo ausente.', 'action': 'Disponibilize o modelo.'})
    capabilities['linux']['completa']['diagnostics'].append({
        'code': 'credential_manifest_missing', 'area': None, 'message': 'Acessos ausentes.', 'action': 'Cadastre os acessos.'})
    html = env.get_template('page.html').render(runner={'available': True, 'message': 'Pronto'}, access_review_capabilities=capabilities)
    source_id = '550e8400-e29b-41d4-a716-446655440000'
    new_id = '550e8400-e29b-41d4-a716-446655440001'
    reviews = [{'id': area, 'name': area, 'state': state, 'can_regenerate': area == 'linux', 'reason': 'Evidência sintética'}
               for area, state in [('windows','collection'), ('linux','document'), ('admanager','success'), ('firewalls','collection')]]
    requests = []
    additional_logs = []
    sample_metrics = {
        'windows': {'windows': {'captures_ok':240,'captures_failed':3,'collection_seconds':1000,'regions':42,'region_seconds':840}},
        'linux': {'zabbix': {'captures_ok':2,'captures_failed':0,'collection_seconds':20},'grafana': {'captures_ok':4,'captures_failed':0,'collection_seconds':30}},
        'admanager': {'admanager': {'captures_ok':2,'captures_failed':0,'collection_seconds':10}},
        'firewalls': {'fortianalyzer': {'captures_ok':1,'captures_failed':0,'collection_seconds':10},'fortimanager': {'captures_ok':2,'captures_failed':0,'collection_seconds':20},'firewalls': {'captures_ok':40,'captures_failed':1,'collection_seconds':400,'regions':40,'region_seconds':400}}
    }
    errors = []
    job_polls = []
    def route_request(route):
        path = route.request.url.split('sentinel-preview.test')[-1]
        if path in ('/static/theme/theme.css', '/static/theme/theme.js'):
            route.fulfill(content_type='text/css' if path.endswith('.css') else 'application/javascript',
                          body=(root / path.lstrip('/')).read_text(encoding='utf-8'))
            return
        if path == '/':
            route.fulfill(content_type='text/html', body=html)
            return
        if path == '/api/revisao-acessos/logs':
            data = {'success': True, 'logs': [{'id': 'auditoria:' + source_id, 'log_label': 'RevAcc_2026-10-20_12:46:48',
                'url': '/revisao-acessos?execucao=' + source_id, 'duration_seconds': 1500, 'reviews': reviews,
                'metrics':sample_metrics,'mode':'completa','windows_output':'ambos',
                'occurred_at': (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()}]+additional_logs}
        elif path == '/api/revisao-acessos/windows-servers':
            data = {'success':True, 'servers':[{'id':'srv01.example.invalid','name':'SRV01'}, {'id':'srv02.example.invalid','name':'SRV02'}]}
        elif path == '/api/revisao-acessos/active':
            data = {'success': True, 'job': None, 'manual_policy': {'blocked': False}}
        elif path == '/api/revisao-acessos/documents':
            data = {'success': True, 'executions': [{'id':source_id, 'label':'Revisão de exemplo', 'count':3, 'area_options':[{'id':area,'label':label} for area,label in [('linux','Linux'),('admanager','ADManager Plus'),('firewalls','Firewalls')]]}]}
        elif path == '/api/revisao-acessos/executions':
            requests.append(route.request.post_data_json)
            data = {'success': True, 'job_id': new_id}
        else:
            job_polls.append(True)
            running = len(job_polls) <= 2
            data = {'success': True, 'job': {'id': new_id, 'kind': 'revisao_acessos', 'status': 'running' if running else 'completed',
                'percent': 49 + len(job_polls) if running else 100, 'message': 'Em execução' if running else 'Concluído',
                'detail': 'A orientação de cada área aparece nas etapas abaixo.',
                'meta': {'audits': ['windows','linux','admanager','firewalls'], 'mode': 'completa', 'windows_output': 'ambos',
                         'events': [{'audit_id': 'admanager', 'status': 'running', 'message': 'Coleta iniciada.'}],
                         'event_count': 1240, 'execution_started_at': time.time() - 120, 'execution_finished_at': time.time()}}}
        route.fulfill(content_type='application/json', body=json.dumps(data))
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('https://sentinel-preview.test/**', route_request)
            page.goto('https://sentinel-preview.test/')
            page.locator('.review-process').first.wait_for()
            assert page.locator('#clearAudits').count() == 1
            assert page.locator('#executionCard').is_visible()
            assert page.locator('#stopExecution').is_visible() and page.locator('#stopExecution').is_disabled()
            assert page.locator('#executionBadge').inner_text() == 'Aguardando'
            assert page.locator('#executionDuration').inner_text() == '00:00'
            assert page.locator('#executionEstimate').inner_text() == '00:00'
            assert page.locator('#executionEvents').is_visible()
            log_box = page.locator('#executionEvents').bounding_box()
            metrics_box = page.locator('.execution-metrics').bounding_box()
            assert abs(log_box['y'] + log_box['height'] - metrics_box['y'] - metrics_box['height']) < 2
            assert page.locator('#documentExecutionDetails').count() == 0
            assert page.locator('.history-table-heading').is_visible()
            assert page.locator('.history-footer #recentLogsStatus').count() == 1
            assert page.locator('.review-history-name .history-file-icon').count() == 1
            assert page.locator('.history-log-button .bi').count() == 1
            assert page.locator('.history-filter-field > .bi').count() == 2
            search_box = page.locator('#historySearch').bounding_box()
            period_box = page.locator('#historyPeriod').bounding_box()
            assert abs(search_box['y'] - period_box['y']) < 1
            assert period_box['height'] >= 36
            assert page.locator('.document-area-options input').count() == 3
            left = page.locator('.run-panel').bounding_box()
            right = page.locator('.review-right-column > .review-operation-card').bounding_box()
            assert abs(left['y'] + left['height'] - right['y'] - right['height']) < 2
            selection_height = page.locator('.run-panel').bounding_box()['height']
            page.locator('#clearAudits').click()
            assert page.locator('#windowsOutputOptions').is_visible()
            assert page.locator('input[name="windowsOutputChoice"]:disabled').count() == 3
            assert abs(page.locator('.run-panel').bounding_box()['height'] - selection_height) < 1
            page.locator('label[for="audit-windows"]').click()
            assert abs(page.locator('.run-panel').bounding_box()['height'] - selection_height) < 1
            assert page.locator('#availabilityTitle').inner_text() == 'Tudo certo!'
            page.locator('#windowsServerSummary').click()
            page.locator('#windowsServerList input').first.wait_for()
            assert page.locator('#windowsServerList input').count() == 2
            assert page.locator('#windowsServerList input:checked').count() == 2
            page.locator('#toggleAllWindowsServers').click()
            assert page.locator('#windowsServerList input:checked').count() == 0
            assert 'somente AD' in page.locator('#windowsServerSummary').inner_text()
            page.locator('#toggleAllWindowsServers').click()
            assert page.locator('#windowsServerList input:checked').count() == 2
            page.locator('#windowsServerList input').first.uncheck()
            page.locator('#toggleAllWindowsServers').click()
            assert page.locator('#windowsServerList input:checked').count() == 2
            page.locator('#windowsServerSearch').fill('SRV02')
            assert page.locator('#windowsServerList label:visible').count() == 1
            page.locator('#toggleAllWindowsServers').click()
            assert page.locator('#windowsServerList input:checked').count() == 0
            page.locator('#toggleAllWindowsServers').click()
            assert page.locator('#windowsServerList input:checked').count() == 2
            page.locator('#windowsServerSummary').click()
            assert page.locator('#windowsServerList').is_hidden()
            page.locator('input[name="windowsOutputChoice"][value=xlsx]').check()
            assert page.locator('#windowsServerOptions').evaluate('(field) => field.disabled'), errors
            page.locator('input[name="windowsOutputChoice"][value=ambos]').check()
            assert not page.locator('#windowsServerOptions').evaluate('(field) => field.disabled'), errors
            assert page.evaluate('''() => {
                const badge=document.createElement('span'); badge.className='history-status warning';
                badge.textContent='⚠ Concluído com alertas'; document.body.append(badge);
                const fits=badge.scrollWidth<=badge.clientWidth; badge.remove(); return fits;
            }''')
            assert 'bi-check-circle-fill' in page.locator('#availabilityIcon').get_attribute('class')
            page.locator('#selectAllAudits').click()
            assert 'bi-x-circle-fill' in page.locator('#availabilityIcon').get_attribute('class')
            for option in page.locator('.document-area-options label').all():
                option.click()
            assert page.locator('#downloadDocuments').is_disabled()
            page.wait_for_function('getComputedStyle(document.getElementById("downloadDocuments")).backgroundColor === "rgb(220, 228, 231)"')
            for option in page.locator('.document-area-options label').all():
                option.click()
            assert page.locator('#downloadDocuments').is_enabled()
            assert page.locator('#windowsOutput').count() == 1
            assert page.locator('.review-availability #statusHelpPanel').count() == 1
            page.locator('#historyPeriod').select_option('7')
            assert page.locator('.review-history-entry:visible').count() == 0
            page.locator('#historyPeriod').select_option('30')
            assert page.locator('.review-history-entry:visible').count() == 1
            page.locator('#historySearch').fill('inexistente')
            assert page.locator('.review-history-entry:visible').count() == 0
            page.locator('#historySearch').fill('')
            page.locator('#historySearch').fill('pendencias')
            assert page.locator('.review-history-entry:visible').count() == 1
            page.locator('#historySearch').fill('Concluído')
            assert page.locator('.review-history-entry:visible').count() == 0
            page.locator('#historySearch').fill((datetime.now(timezone.utc) - timedelta(days=10)).astimezone().strftime('%d/%m/%Y'))
            assert page.locator('.review-history-entry:visible').count() == 1
            page.locator('#historySearch').fill('RevAcc_2026')
            assert page.locator('.review-history-entry:visible').count() == 1
            page.locator('#historySearch').fill('')
            assert page.locator('.review-process').count() == 4
            assert page.locator('.review-state-legend').count() == 1
            assert page.locator('input[name=executionMode]').count() == 0
            assert page.locator('#windowsOutput option').evaluate_all('(items) => items.map(item => item.value)') == ['evidencias', 'xlsx', 'ambos']
            output_box = page.locator('#windowsOutputOptions').bounding_box()
            actions_box = page.locator('.execution-actions').bounding_box()
            assert actions_box['y'] - output_box['y'] - output_box['height'] >= 7
            selection_box = page.locator('.run-panel').bounding_box()
            assert 10 <= selection_box['y'] + selection_box['height'] - actions_box['y'] - actions_box['height'] <= 15
            assert page.locator('#statusHelpPanel').is_visible()
            issues = page.locator('#statusIssues').inner_text()
            issues = ''.join(char for char in unicodedata.normalize('NFD', issues) if unicodedata.category(char) != 'Mn')
            assert 'Os modelos (DOCX) dos relatorios nao foram encontrados:' in issues, repr(issues)
            assert 'Linux' in issues and 'ADManager Plus' in issues and 'Firewalls' in issues
            page.get_by_role('button', name='Gerar documentos novamente', exact=True).click()
            assert page.locator('.review-recovery input:disabled').count() == 3
            page.locator('.review-recovery input[value=linux]').check()
            page.get_by_role('button', name='Gerar 1 documento(s)', exact=True).click()
            page.wait_for_function('document.getElementById("executionEstimate").textContent === "Calculando…"')
            assert page.locator('#executionStage').inner_text() == 'ADManager Plus (3/4)'
            assert page.locator('#executionEventCount').inner_text() == '1240'
            gears = page.locator('#executionStateIcon .bi-gear')
            assert gears.count() == 2
            assert all(gear.is_visible() for gear in gears.all())
            assert gears.first.evaluate('(icon) => getComputedStyle(icon, "::before").content') not in ('none', 'normal', '""')
            assert gears.evaluate_all('(icons) => icons.map(i=>getComputedStyle(i).animationDirection)') == ['normal', 'reverse']
            assert gears.evaluate_all('(icons) => icons.map(i=>getComputedStyle(i).animationDuration)') == ['8s', '5.6s']
            page.wait_for_function('document.querySelector(".execution-gear-large").getAnimations()[0].currentTime > 100')
            page.emulate_media(reduced_motion='reduce')
            assert gears.evaluate_all('(icons) => icons.every(i=>getComputedStyle(i).animationName === "none")')
            page.emulate_media(reduced_motion='no-preference')
            gears.first.evaluate('(icon) => window.testRunningGear = icon')
            page.wait_for_function('document.getElementById("progressPercent").textContent === "51%"')
            assert gears.first.evaluate('(icon) => icon === window.testRunningGear')
            output = root / 'instance/access_review/runtime/front-preview'
            output.mkdir(parents=True, exist_ok=True)
            page.locator('#executionStateIcon').screenshot(path=str(output / 'running-gears.png'))
            page.wait_for_function('document.getElementById("executionBadge").textContent === "Concluído"')
            assert page.locator('#executionEstimate').inner_text() == '00:00'
            assert page.locator('#executionStateIcon .execution-gears').count() == 0
            assert page.locator('#executionStateIcon .bi-check-circle').is_visible()
            assert requests == [{'mode': 'somente_montagem', 'audits': ['linux'], 'source_execution_id': source_id}]
            assert not errors, errors
            output = root / 'instance/access_review/runtime/front-preview'
            output.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output / 'desktop.png'), full_page=True)
            page.evaluate("document.documentElement.dataset.sentinelTheme = 'dark'")
            page.wait_for_function('getComputedStyle(document.querySelector(".history-table-heading")).backgroundColor === "rgb(29, 40, 51)"')
            # Theme colors transition independently of the heading background.
            page.wait_for_function('''() =>
                [...document.querySelectorAll('.review-area-choice, .document-area-options label')]
                    .every(element => element.getAnimations().every(animation =>
                        ['finished', 'idle'].includes(animation.playState)))
            ''')
            for selector in ('#progressDetail', '.execution-metrics strong', '.history-table-heading', '#executionEvents', '.review-area-choice', '#historyPeriod'):
                contrast = page.locator(selector).first.evaluate('''element => {
                    const rgb = value => value.match(/[\\d.]+/g).map(Number);
                    const luminance = values => values.slice(0, 3).map(v => {
                        v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
                    }).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
                    let parent = element, background;
                    do { background = rgb(getComputedStyle(parent).backgroundColor); parent = parent.parentElement; }
                    while (background[3] === 0 && parent);
                    const foreground = luminance(rgb(getComputedStyle(element).color));
                    const back = luminance(background);
                    return (Math.max(foreground, back) + .05) / (Math.min(foreground, back) + .05);
                }''')
                assert contrast >= 4.5, (selector, contrast)
            page.screenshot(path=str(output / 'desktop-dark.png'), full_page=True)
            page.set_viewport_size({'width': 390, 'height': 844})
            page.screenshot(path=str(output / 'mobile-dark.png'), full_page=True)
            page.evaluate("document.documentElement.dataset.sentinelTheme = 'light'")
            page.screenshot(path=str(output / 'mobile.png'), full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), page.evaluate('Array.from(document.querySelectorAll("body *")).filter(e=>e.getBoundingClientRect().right>innerWidth).map(e=>e.id||e.className).slice(0,15)')
            import copy
            previous_metrics = copy.deepcopy(sample_metrics)
            previous_metrics['firewalls']['firewalls'].update(captures_ok=37,regions=37,region_seconds=444)
            additional_logs.append({'id':'auditoria:previous-success','log_label':'Coleta anterior',
                'url':'/revisao-acessos?execucao=previous-success','duration_seconds':1800,
                'reviews':[dict(review,state='success') for review in reviews],
                'mode':'completa','windows_output':'ambos','metrics':previous_metrics,
                'occurred_at':(datetime.now(timezone.utc)-timedelta(days=60)).isoformat()})
            page.set_viewport_size({'width':1440,'height':1000})
            page.reload()
            page.locator('.history-metrics-button').first.click()
            assert page.locator('.metrics-card strong').all_text_contents() == ['00:25:00','291','4','6','—','1 / 4']
            assert page.locator('.metrics-table tbody tr').count()==6
            assert page.locator('.metrics-card span .bi').count()==6
            assert page.locator('.metrics-table tbody .metrics-system-icon').count()==6
            assert page.locator('.metrics-table tbody tr').filter(has_text='Grafana').locator('.bi-graph-up').count()==1
            page.locator('#executionMetricsModal').evaluate("e=>{e.style.display='block';e.classList.add('show');e.removeAttribute('aria-hidden');}")
            page.locator('#executionMetricsModal').dispatch_event('show.bs.modal')
            page.wait_for_function("[...document.querySelectorAll('[data-count-final]')].some(e=>e.textContent!==e.dataset.countFinal)")
            page.wait_for_function("[...document.querySelectorAll('[data-count-final]')].every(e=>e.textContent===e.dataset.countFinal)")
            page.wait_for_function("!document.getElementById('executionMetricsModal').classList.contains('metrics-opening')")
            assert page.locator('#metricsSystem option[value=firewalls]').count()==0
            page.locator('#metricsSystem').select_option('fortimanager')
            page.wait_for_function("[...document.querySelectorAll('[data-count-final]')].every(e=>e.textContent===e.dataset.countFinal)")
            assert page.locator('.metrics-card strong').all_text_contents() == ['00:07:00','42','1','1','—','40']
            assert '+3' in page.locator('.metrics-comparison').inner_text()
            assert page.locator('.metrics-gauge strong').inner_text()=='6 capturas/min'
            assert page.locator('.metrics-gauge small').inner_text()=='Escala fixa: 0–15 capturas/min'
            assert page.locator('.metrics-compare-heading > span').nth(1).inner_text()=='x'
            assert '(Passada)' in page.locator('.metrics-compare-heading').inner_text()
            assert '(Atual)' in page.locator('.metrics-compare-heading').inner_text()
            assert page.locator('.metrics-gauge-needle').evaluate('e=>getComputedStyle(e).animationName')=='metrics-needle'
            # The preview uses a Bootstrap stub; reveal the already-rendered modal for visual QA.
            page.locator('#executionMetricsModal').evaluate("e=>{e.style.display='block';e.classList.add('show');e.removeAttribute('aria-hidden');}")
            page.wait_for_function("document.getElementById('executionMetricsModal').getAnimations({subtree:true}).every(a=>['finished','idle'].includes(a.playState))")
            assert page.locator('#executionMetricsModal .modal-header').evaluate("e=>{const r=e.getBoundingClientRect();return e.contains(document.elementFromPoint(r.x+20,r.y+20));}")
            page.screenshot(path=str(output/'metrics-light.png'),full_page=True)
            page.evaluate("document.documentElement.dataset.sentinelTheme='dark'")
            page.screenshot(path=str(output/'metrics-dark.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':844})
            page.screenshot(path=str(output/'metrics-mobile.png'),full_page=True)
            assert page.locator('#executionMetricsModal').evaluate('e=>e.scrollWidth<=innerWidth')
            page.emulate_media(reduced_motion='reduce')
            page.locator('#metricsSystem').select_option('all')
            assert page.locator('#executionMetricsModal').evaluate("e=>[...e.querySelectorAll('[data-count-final]')].every(n=>n.textContent===n.dataset.countFinal)")
            assert page.locator('.metrics-bar').first.evaluate('e=>getComputedStyle(e).animationName')=='none'
            assert page.locator('.metrics-gauge-needle').evaluate('e=>getComputedStyle(e).animationName')=='none'
            for pace,captures,seconds,angle in [(0,0,120,-90),(1,2,120,-78),(15,2,8,90),(30,2,4,90)]:
                sample_metrics['linux']['zabbix']['captures_ok']=captures
                sample_metrics['linux']['zabbix']['collection_seconds']=seconds
                page.reload()
                page.locator('.history-metrics-button').first.click()
                page.locator('#metricsSystem').select_option('zabbix',force=True)
                assert page.locator('.metrics-gauge strong').text_content()==f'{pace} capturas/min'
                assert float(page.locator('.metrics-gauge-needle').evaluate("e=>e.style.getPropertyValue('--gauge-angle').replace('deg','')"))==angle
                expected_color='rgb(217, 74, 96)' if pace<3 else 'rgb(22, 121, 208)'
                assert page.locator('.metrics-gauge-needle').evaluate('e=>getComputedStyle(e).color')==expected_color
            additional_logs[0]['metrics']={}
            page.reload()
            page.locator('.history-metrics-button').first.click()
            assert page.locator('.metrics-comparison .metrics-bar').count()==2
            sample_metrics.clear()
            page.reload()
            page.locator('.history-metrics-button').first.click()
            assert page.locator('.metrics-card strong').nth(1).text_content()=='—'
            assert page.locator('.metrics-gauge small').text_content()=='Sem medição de ritmo'
            assert page.locator('.metrics-comparison .metrics-bar').count()==2
            timings=page.locator('.history-metrics-button').first.evaluate('''button=>Array.from({length:20},()=>{
                const start=performance.now();button.click();return performance.now()-start;
            })''')
            median=sorted(timings)[len(timings)//2]
            assert median<100,(median,timings)
            print(f'Metricas: render mediano {median:.2f} ms; barras/ponteiro sem animacao continua; movimento reduzido OK')
            assert not errors,errors
            print('Interface: bloqueios agrupados, saídas Windows, histórico e recuperação — OK')
        finally:
            browser.close()


if __name__ == '__main__':
    main()
