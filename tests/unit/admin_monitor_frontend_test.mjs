// Executa o JavaScript real contra DOM sintético e a aplicação local de simulação.
// Não abre navegador, carrega configurações corporativas ou chama Graph.
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import assert from 'node:assert/strict';

export async function runDetailPaginationRegression() {
    const source = await readFile(new URL('../../static/admin_monitor/monitor.js', import.meta.url), 'utf8');
    const escapeLine = source.split('\n').find(line => line.includes('const escape ='));
    const start = source.indexOf('    function detailRows(');
    const end = source.indexOf('    async function loadDetail(', start);
    assert.ok(escapeLine && start >= 0 && end > start);
    const context = {};
    vm.runInNewContext(escapeLine + '\n' + source.slice(start, end) + '\nthis.append = appendDetailTable;', context);
    const container = () => ({
        innerHTML: '',
        querySelector(selector) {
            assert.equal(selector, 'tbody');
            if (!this.innerHTML.includes('<tbody>')) return null;
            return { insertAdjacentHTML: (position, rows) => {
                assert.equal(position, 'beforeend');
                this.innerHTML = this.innerHTML.replace('</tbody>', rows + '</tbody>');
            } };
        },
    });
    const auth = container(), locks = container();
    const columns = [['Evento', item => item.id], ['Origem', item => item.origin]];
    const rows = Array.from({length:45}, (_, index) => ({id:index + 1, origin:'APP-SIMULADO'}));
    for (const page of [rows.slice(0,20), rows.slice(20,40), rows.slice(40), []]) context.append(auth, page, columns);
    assert.equal((auth.innerHTML.match(/<thead>/g) || []).length, 1);
    const outcomes = container();
    context.append(outcomes, ['success','failure','negotiation','<script>synthetic</script>'].map(outcome => ({outcome})),
        [['Resultado', item => item.outcome, 'authentication-result']]);
    for (const [tone, label] of [['success','Sucesso'],['failure','Falha'],['negotiation','Etapa de autenticação'],['unknown','Não informado']]) {
        assert.ok(outcomes.innerHTML.includes('class="auth-result ' + tone + '"'));
        assert.ok(outcomes.innerHTML.includes('</svg><span>' + label + '</span>'));
    }
    assert.equal((outcomes.innerHTML.match(/viewBox="0 0 24 24" aria-hidden="true" focusable="false"/g) || []).length, 4);
    assert.equal((outcomes.innerHTML.match(/<circle cx="12" cy="12" r="10"\/>/g) || []).length, 4);
    assert.ok(!outcomes.innerHTML.includes('<script>'));
    assert.equal((auth.innerHTML.match(/<table /g) || []).length, 1);
    assert.equal((auth.innerHTML.match(/<tbody>([\s\S]*)<\/tbody>/)[1].match(/<tr>/g) || []).length, 45);
    assert.deepEqual([...auth.innerHTML.matchAll(/<tr><td>(\d+)<\/td>/g)].map(match => Number(match[1])), rows.map(row => row.id));
    context.append(locks, [], columns);
    context.append(locks, [], columns);
    assert.equal((locks.innerHTML.match(/Nenhum registro encontrado/g) || []).length, 1);
    context.append(locks, [{id:4740, origin:'<script>synthetic</script>'}], columns);
    context.append(locks, [{id:4767, origin:'DC-SIMULADO'}], columns);
    assert.equal((locks.innerHTML.match(/<thead>/g) || []).length, 1);
    assert.ok(!locks.innerHTML.includes('Nenhum registro encontrado'));
    assert.ok(locks.innerHTML.includes('&lt;script&gt;synthetic&lt;/script&gt;'));
    assert.equal((auth.innerHTML.match(/<thead>/g) || []).length, 1);
    return {result:'OK', pages:3, authentication_rows:45, headers_per_history:1,
        covered:['paginação','página vazia','históricos independentes','estado vazio','escape HTML','ícones e texto dos resultados']};
}

export async function runFortinetTabRefreshRegression() {
    const source = await readFile(new URL('../../static/admin_monitor/monitor.js', import.meta.url), 'utf8');
    const start = source.indexOf('    async function changeArea(');
    const end = source.indexOf("    root.addEventListener('click'", start);
    assert.ok(start >= 0 && end > start);
    const target = '/admin-logins?refresh=1&area=fortinet';
    const elements = new Map();
    const get = key => { if (!elements.has(key)) elements.set(key, {dataset:{fortiUrl:target}, hidden:false}); return elements.get(key); };
    let adLoads = 0;
    let href = 'http://127.0.0.1/admin-logins?area=fortinet';
    const location = {get href() { return href; }, set href(value) { href = new URL(value, href).href; }};
    const context = {URL, location,
        history:{replaceState:()=>{}}, root:{querySelectorAll:()=>[]}, $:get,
        reduced:{matches:true}, load:async()=>{adLoads++;}, blink:()=>{}};
    vm.runInNewContext("let area='fortinet';\n" + source.slice(start,end) + '\nthis.change = changeArea;', context);
    await context.change('fortinet');
    assert.equal(context.location.href, 'http://127.0.0.1/admin-logins?area=fortinet');
    await context.change('ad');
    assert.equal(adLoads, 1);
    await context.change('fortinet');
    assert.equal(context.location.href, 'http://127.0.0.1/admin-logins?area=fortinet');
    context.location.href = 'http://127.0.0.1/admin-logins?area=fortinet';
    await context.change('fortinet');
    assert.equal(context.location.href, 'http://127.0.0.1/admin-logins?area=fortinet');
    return {result:'OK', covered:['entrada inicial sem recarga','retorno AD/Fortinet sem refresh','clique na aba já ativa não recarrega']};
}

export async function runMonitorSimulation(baseUrl = 'http://127.0.0.1:5089', options = {}) {
    assert.equal(new URL(baseUrl).hostname, '127.0.0.1');
    const rootPath = new URL('../../', import.meta.url);
    const source = await readFile(new URL('static/admin_monitor/monitor.js', rootPath), 'utf8');
    const bellSource = await readFile(new URL('static/notifications/notifications.js', rootPath), 'utf8');
    const response = await fetch(baseUrl + '/admin-logins?area=ad');
    assert.equal(response.status, 200);
    const html = await response.text();
    const initial = await (await fetch(baseUrl + '/api/admin-monitor/ad')).json();
    const sid = initial.accounts.find(item => item.account_name === 'svc.nova').account_sid;
    const elements = new Map(), events = new Map(), intervals = [], requests = [];
    class Element {
        get innerHTML() { return this._html || ''; }
        set innerHTML(value) { this._html = value; this.nodes?.clear(); this.children = []; }
        constructor() {
            this.dataset = {}; this.attrs = {}; this.hidden = false; this.disabled = false;
            this.value = ''; this.innerHTML = ''; this.textContent = ''; this.style = {};
            this.children = []; this.listeners = new Map(); this.nodes = new Map();
            const classes = new Set();
            this.classList = { contains: key => classes.has(key), toggle: (key, on) => on ? classes.add(key) : classes.delete(key) };
        }
        addEventListener(type, callback) { this.listeners.set(type, callback); }
        setAttribute(key, value) { this.attrs[key] = String(value); }
        querySelector(key) {
            if (key === 'tbody') {
                if (!this.innerHTML.includes('<tbody>')) return null;
                return { insertAdjacentHTML: (_, value) => { this.innerHTML = this.innerHTML.replace('</tbody>', value + '</tbody>'); } };
            }
            if (!this.nodes.has(key)) this.nodes.set(key, new Element()); return this.nodes.get(key);
        }
        querySelectorAll() { return []; }
        replaceChildren() { this.children = []; this.innerHTML = ''; }
        append(...items) { this.children.push(...items); }
        appendChild(item) { this.children.push(item); }
        insertAdjacentHTML(_, value) { this.innerHTML += value; }
        focus() { this.focused = true; }
        scrollIntoView() { this.scrolled = true; }
    }
    const get = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
    const root = get('admin-monitor');
    root.dataset = { area: 'ad', api: '/api/admin-monitor/ad' };
    root.querySelector = selector => get(selector.replace(/^#/, ''));
    const fortiCards = [...html.matchAll(/class="ad-metric stat-card[^"\n]*" data-filter="([^"]+)"/g)]
        .map(match => Object.assign(new Element(), { dataset: { filter: match[1] } }));
    const devices = [...html.matchAll(/class="device-card [^"]+" data-state="([^"]+)" data-nome="([^"]+)"/g)]
        .map(match => Object.assign(new Element(), { dataset: { state: match[1], name: match[2] } }));
    const tabs = ['fortinet', 'ad'].map(area => Object.assign(get('tab-' + area), { dataset: { area } }));
    root.querySelectorAll = selector => {
        if (selector === '[role="tab"]') return tabs;
        if (selector === '.stat-card[data-filter]' || selector === '.stat-card') return fortiCards;
        if (selector === '.device-card') return devices;
        return [];
    };
    get('notificationWidget').dataset = { listUrl:'/api/notifications', seenUrl:'/api/notifications/seen', clearUrl:'/api/notifications/clear' };
    get('notificationPanel').hidden = true;
    get('simulation-account').value = sid;
    const fortiUrl = html.match(/id="monitor-refresh" data-forti-url="([^"]+)"/)[1].replaceAll('&amp;', '&');
    get('monitor-refresh').dataset.fortiUrl = fortiUrl;
    let failures = false, refreshEvents = 0;
    const window = {
        matchMedia: () => ({ matches:true }),
        addEventListener: (name, fn) => events.set(name, fn),
        dispatchEvent: event => { if (event.type === 'sentinel:notifications-refresh') refreshEvents++; events.get(event.type)?.(); return true; },
        setTimeout: () => 1, clearTimeout: () => {},
    };
    const document = { title:'Monitoramento de Admins', hidden:false,
        getElementById:get, createElement:() => new Element(), addEventListener:() => {} };
    let browserHref = baseUrl + '/admin-logins?area=ad' + (options.linkedAccount ? '&account=' + encodeURIComponent(options.linkedAccount === true ? sid : options.linkedAccount) : '');
    const location = {get href() { return browserHref; }, set href(value) { browserHref = new URL(value, browserHref).href; }};
    const context = vm.createContext({ window, document, URL, Date, AbortController, Event:class { constructor(type) { this.type = type; } },
        location, history:{ replaceState:(_, __, url) => { location.href = String(url); } },
        setInterval: (fn, ms) => intervals.push({ fn, ms }),
        fetch: async (path, options) => {
            assert.ok(path.startsWith('/api/') || path === '/simulation');
            requests.push(path);
            if (failures && path.startsWith('/api/admin-monitor/ad')) throw new Error('Falha sintética de consulta');
            return fetch(baseUrl + path, options);
        },
    });
    async function until(check) {
        const deadline = Date.now() + 10000;
        while (!check()) { if (Date.now() > deadline) throw new Error('Estado esperado não observado no DOM sintético'); await new Promise(resolve => setTimeout(resolve, 10)); }
    }
    const text = node => node.textContent + node.innerHTML + node.children.map(text).join(' ');
    const row = () => get('ad-accounts').innerHTML.match(new RegExp('<tr class="status-[^"]+" data-sid="' + sid + '">.*?</tr>'))?.[0] || '';
    async function click(selector, element) {
        await root.listeners.get('click')({ target: { closest:key => key === selector ? element : null } });
    }
    async function simulate(action) {
        get('simulation-account').value = sid;
        await click('[data-simulation]', Object.assign(new Element(), { dataset:{ simulation:action } }));
    }
    vm.runInContext(bellSource, context, { filename:'notifications.js' });
    vm.runInContext(source, context, { filename:'monitor.js' });
    await until(() => row().includes('Sem eventos hoje') && get('notificationList').children.length > 0);
    if (options.linkedAccount) {
        if (options.linkedAccount === true) {
            const details = get('detail-' + sid);
            await until(() => details.querySelector('.account-detail-inner').focused);
            assert.equal(details.hidden, false);
            assert.equal(details.scrolled, true);
            assert.ok(details.querySelector('.account-detail-inner').innerHTML.includes('svc.nova'));
            assert.ok(requests.includes('/api/admin-monitor/ad/' + sid + '?offset=0'));
        } else {
            await until(() => get('ad-message').textContent.includes('não está no escopo ativo'));
            assert.ok(!requests.some(path => path.includes(encodeURIComponent(options.linkedAccount))));
        }
        return {result:'OK', scenario:options.linkedAccount === true ? 'link abre e focaliza detalhes da conta' : 'link fora do escopo é tratado sem consulta indevida'};
    }
    assert.deepEqual([...get('ad-metrics').innerHTML.matchAll(/<span>([^<]+)<\/span>/g)].map(match => match[1]),
        ['Contas Monitoradas','OK','Bloqueio','Avisos Críticos','Aviso Preventivo','Sem eventos']);
    await simulate('protocols');
    assert.ok(row().includes('1 na janela de 1h'));
    const beforeDuplicate = row();
    await simulate('duplicate');
    assert.equal(row(), beforeDuplicate);
    await click('[data-account]', Object.assign(new Element(), { dataset:{ account:sid } }));
    const details = get('detail-' + sid);
    assert.equal(details.hidden, false);
    assert.ok(details.querySelector('.account-detail-inner').innerHTML.includes('svc.nova'));
    assert.ok(details.querySelector('.account-detail-inner').innerHTML.indexOf('<h5>Bloqueios e verificações')
        < details.querySelector('.account-detail-inner').innerHTML.indexOf('<h5>Autenticações'));
    assert.ok(details.querySelector('.account-detail-inner').querySelector('.detail-auth').innerHTML.includes('4771'));
    assert.ok(details.querySelector('.account-detail-inner').querySelector('.detail-auth').innerHTML.includes('auth-result failure'));
    await click('[data-account]', Object.assign(new Element(), { dataset:{ account:sid } }));
    assert.equal(details.hidden, true);
    await simulate('failure');
    assert.ok(row().includes('Aviso preventivo'));
    await until(() => text(get('notificationList')).includes('Aviso preventivo de autenticação'));
    await simulate('failure');
    assert.ok(row().includes('Aviso crítico'));
    await until(() => text(get('notificationList')).includes('Falhas críticas de autenticação'));
    await simulate('lock');
    assert.ok(row().includes('status-blocked'));
    await simulate('hold');
    for (const action of ['advance','advance5','advance5']) await simulate(action);
    assert.ok(row().includes('Bloqueio registrado'));
    let account = (await (await fetch(baseUrl + '/api/admin-monitor/ad')).json()).accounts.find(item => item.account_sid === sid);
    assert.equal(account.check_error, 'lockout_checks_exhausted');
    assert.equal(account.next_check_at_utc, null);
    await simulate('unlock');
    assert.ok(!row().includes('status-blocked'));
    await until(() => text(get('notificationList')).includes('Desbloqueio registrado'));
    await simulate('success');
    assert.ok(row().includes('Sem aviso na janela'));
    await click('[data-ad-filter]', Object.assign(new Element(), { dataset:{ adFilter:'normal' } }));
    assert.ok(row().includes(sid));
    await click('[data-ad-filter]', Object.assign(new Element(), { dataset:{ adFilter:'blocked' } }));
    assert.equal(row(), '');
    await click('[data-ad-filter]', Object.assign(new Element(), { dataset:{ adFilter:'all' } }));
    const snapshot = get('ad-accounts').innerHTML;
    failures = true;
    await click('#monitor-refresh', get('monitor-refresh'));
    assert.equal(get('ad-accounts').innerHTML, snapshot);
    assert.ok(get('ad-message').textContent.includes('não foram atualizados'));
    failures = false;
    await click('#monitor-refresh', get('monitor-refresh'));
    await fetch(baseUrl + '/simulation', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({sid, action:'failure'}) });
    const periodic = intervals.find(item => item.ms === 30000);
    assert.ok(periodic);
    periodic.fn();
    await until(() => row().includes('1 na janela de 1h'));
    const requestsBeforeFortinet = requests.length;
    await click('[role="tab"]', tabs[0]);
    assert.equal(get('panel-ad').hidden, true);
    assert.equal(get('panel-fortinet').hidden, false);
    assert.equal(requests.length, requestsBeforeFortinet);
    assert.equal(new URL(context.location.href).searchParams.get('area'), 'fortinet');
    assert.equal(new URL(context.location.href).searchParams.has('refresh'), false);
    await click('#monitor-refresh', get('monitor-refresh'));
    assert.equal(context.location.href, new URL(fortiUrl, baseUrl).href);
    const fortiRefreshResponse = await fetch(new URL(fortiUrl, baseUrl));
    assert.equal(fortiRefreshResponse.status, 200);
    assert.deepEqual(fortiCards.map(card => card.dataset.filter), ['total','ok','alerta','indisponivel','offline']);
    // O mesmo dispositivo pode entrar em Offline e em outro filtro.
    const expected = {total:6, ok:3, alerta:1, indisponivel:2, offline:2};
    for (const card of fortiCards) {
        card.listeners.get('click')();
        assert.equal(devices.filter(device => !device.hidden).length, expected[card.dataset.filter]);
        assert.equal(card.attrs['aria-pressed'], 'true');
        assert.equal(fortiCards.filter(item => item.classList.contains('active')).length, 1);
    }
    fortiCards[0].listeners.get('click')();
    await click('[role="tab"]', tabs[1]);
    assert.equal(get('panel-ad').hidden, false);
    for (let index = 0; index < 22; index++) {
        const generated = await fetch(baseUrl + '/simulation', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({sid, action:'failure'}) });
        assert.equal(generated.status, 200);
    }
    await click('[data-account]', Object.assign(new Element(), { dataset:{ account:sid } }));
    const authHistory = get('detail-' + sid).querySelector('.account-detail-inner').querySelector('.detail-auth');
    assert.equal((authHistory.innerHTML.match(/<thead>/g) || []).length, 1);
    await click('[data-detail-more]', Object.assign(new Element(), { dataset:{ detailMore:sid, offset:'20' } }));
    assert.equal((authHistory.innerHTML.match(/<thead>/g) || []).length, 1);
    const fullHistory = await (await fetch(baseUrl + '/api/admin-monitor/ad/' + sid + '?limit=100')).json();
    const displayedRows = (authHistory.innerHTML.match(/<tbody>([\s\S]*)<\/tbody>/)[1].match(/<tr>/g) || []).length;
    assert.equal(displayedRows, fullHistory.authentications.length);
    await click('[data-account]', Object.assign(new Element(), { dataset:{ account:sid } }));
    assert.ok(refreshEvents > 0);
    const css = await readFile(new URL('static/admin_monitor/monitor.css', rootPath), 'utf8');
    assert.ok(css.includes('--am-purple:#7030a0') && css.includes('--am-purple:#d9b8ff'));
    return { result:'OK', mode:'DOM sintético + JavaScript real + API/worker/SQLite reais locais',
        graph:'nenhuma chamada real', requests:requests.length,
        scenarios:['protocolos','duplicados','detalhes e recolhimento','paginação sem repetir cabeçalhos','preventivo','crítico','sino imediato','bloqueio',
            'duas consultas extras','desbloqueio','sucesso','filtros AD','erro e recuperação',
            'atualização periódica','abas','cinco filtros Fortinet','seleção acessível'] };
}
