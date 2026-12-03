// Executa o JavaScript real contra DOM sintético e a aplicação local de simulação.
// Não abre navegador, carrega configurações corporativas ou chama Graph.
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import assert from 'node:assert/strict';

export async function runOverviewRegression() {
    const source = await readFile(new URL('../../static/admin_monitor/monitor.js', import.meta.url), 'utf8');
    const elements = new Map();
    const context = {
        $: key => { if (!elements.has(key)) elements.set(key, {}); return elements.get(key); },
        accounts: [
            {account_name:'<blocked>', account_sid:'one', locked_out:1, severity:'critical'},
            {account_name:'expiry', account_sid:'two', severity:'normal', password_expiry:{status:'expired',expired_days:3}},
            {account_name:'healthy', account_sid:'three', severity:'normal', events_today:1},
        ],
        snapshot: {monthly_summary:{months:[{month:'2026-10',access:2,lockouts:1,expired:0},{month:'2026-11',access:0,lockouts:0,expired:0}]}},
        escape: value => String(value ?? '').replaceAll('<','&lt;').replaceAll('>','&gt;'),
        time: value => value,
    };
    const helpers = source.slice(source.indexOf('    const passwordWarning ='), source.indexOf('    async function request'));
    const overview = source.slice(source.indexOf('    function renderOverview('), source.indexOf('    function renderHistory('));
    vm.runInNewContext(helpers + overview + '\nrenderOverview();', context);
    assert.equal(elements.get('#ad-blocked-count').textContent, '1');
    assert.equal(elements.get('#ad-expired-count').textContent, '1');
    assert.ok(elements.get('#ad-blocked-list').innerHTML.includes('&lt;blocked&gt;'));
    assert.ok(elements.get('#ad-expired-list').innerHTML.includes('expiry'));
    assert.ok(!elements.get('#ad-expired-list').innerHTML.includes('healthy'));
    assert.ok(elements.get('#ad-monthly-chart').innerHTML.includes('2026-10: 3 alertas'));
    assert.ok(elements.get('#ad-monthly-chart').innerHTML.includes('2026-11: 0 alertas'));
    assert.ok(!source.includes('ad-monthly-note'));
    assert.ok(elements.get('#ad-monthly-chart').innerHTML.includes('data-count-to="2"'));
    assert.ok(elements.get('#ad-monthly-chart').innerHTML.includes('data-count-to="1"'));
    assert.ok(elements.get('#ad-expired-list').innerHTML.includes('ad-legend-dot purple'));
    assert.ok(elements.get('#ad-blocked-list').innerHTML.includes('ad-legend-dot red'));
    assert.ok(elements.get('#ad-account-ranking').innerHTML.includes('Ranking indispon'));
    context.snapshot.monthly_summary.account_ranking={month:'2026-11',accounts:[
        {account_name:'<blocked>',account_sid:'one',total:5,access:3,lockouts:2,expired:0}
    ]};
    vm.runInNewContext('renderOverview();', context);
    assert.ok(elements.get('#ad-account-ranking').innerHTML.includes('&lt;blocked&gt;'));
    assert.ok(elements.get('#ad-account-ranking').innerHTML.includes('data-overview-account="one"'));
    assert.ok(elements.get('#ad-account-ranking').innerHTML.includes('5 alertas; 3 de acesso, 2 de bloqueio'));
    assert.ok(elements.get('#ad-ranking-month').textContent.includes('11/2026'));
    const counter = {dataset:{countTo:'10'},textContent:'10'};
    const frames = [];
    context.root = {querySelectorAll: () => [counter]};
    context.reduced = {matches:false};
    context.performance = {now: () => 0};
    context.requestAnimationFrame = callback => frames.push(callback);
    vm.runInNewContext('renderOverview(true);', context);
    assert.equal(counter.textContent, '0');
    frames.shift()(900);
    assert.equal(counter.textContent, '9');
    frames.shift()(1800);
    assert.equal(counter.textContent, '10');
    assert.ok(elements.get('#ad-blocked-list').innerHTML.includes('ad-account-enter'));
    context.reduced.matches = true;
    vm.runInNewContext('renderOverview(true);', context);
    assert.equal(frames.length, 0);
    assert.ok(!elements.get('#ad-monthly-chart').innerHTML.includes('ad-bar-enter'));
}

export async function runPasswordExpiryDisplayRegression() {
    const source = await readFile(new URL('../../static/admin_monitor/monitor.js', import.meta.url), 'utf8');
    const start = source.indexOf('    const passwordWarning =');
    const end = source.indexOf('    async function request', start);
    const context = {};
    vm.runInNewContext(source.slice(start, end) + '\nthis.helpers={status,label,passwordLabel,matchesFilter};', context);
    const {status, label, passwordLabel, matchesFilter} = context.helpers;
    const account = {locked_out:null, severity:'normal', events_today:0};
    assert.equal(status(account), 'idle');
    assert.equal(passwordLabel(account), '—');
    const expiring = {...account, password_expiry:{status:'valid',days_remaining:14}};
    assert.equal(status(expiring), 'warning');
    assert.equal(passwordLabel(expiring), '14 Dias');
    const expired = {...account, password_expiry:{status:'expired',expired_days:4}};
    assert.equal(status(expired), 'expired');
    assert.equal(label(expired), 'Senha expirada');
    assert.equal(passwordLabel(expired), 'Expirada há 04 Dias');
    assert.equal(status({...expired,locked_out:1}), 'blocked');
    assert.equal(status({...account,password_expiry:{status:'unavailable'}}), 'idle');
    for (const [days, value] of [[87,'87 Dias'],[34,'34 Dias'],[12,'12 Dias'],[1,'01 Dia']]) {
        assert.equal(passwordLabel({...account,password_expiry:{status:'valid',days_remaining:days}}), value);
    }
    const accessAndPassword = {...expired, severity:'critical'};
    assert.equal(matchesFilter(accessAndPassword, 'critical'), true);
    assert.equal(matchesFilter(accessAndPassword, 'expired'), true);
    assert.equal(matchesFilter(accessAndPassword, 'normal'), false);
    assert.equal(matchesFilter(expiring, 'warning'), true);
    assert.equal(matchesFilter({...expired,severity:'warning'}, 'warning'), false);
    assert.equal(matchesFilter({...expired,severity:'warning'}, 'critical'), true);
    assert.equal(status({...account,severity:'warning'}), 'access-warning');
    assert.equal(matchesFilter({...account,severity:'warning'}, 'critical'), true);
    assert.equal(matchesFilter({...account,severity:'warning'}, 'warning'), false);
    const missingHistory={...account,access_data_available:false};
    assert.equal(status(missingHistory),'unavailable');
    assert.equal(matchesFilter(missingHistory,'idle'),false);
    assert.equal(matchesFilter(missingHistory,'normal'),false);
    assert.equal(status({...missingHistory,locked_out:1}),'blocked');
    assert.equal(status({...missingHistory,password_expiry:{status:'valid',days_remaining:7}}),'warning');
    assert.equal(matchesFilter({...expired,locked_out:1}, 'blocked'), true);
    assert.equal(matchesFilter({...expired,locked_out:1}, 'expired'), true);
    assert.ok(source.includes('escape(passwordLabel(a))'));
    assert.ok(source.includes('colspan="7"'));
    return {result:'OK',covered:['coluna Validade','formatação 87/34/12/01 Dia','dias de atraso','filtros sobrepostos','bloqueio separado','consulta indisponível','escape HTML']};
}

export async function runAccountSortingRegression() {
    const source = await readFile(new URL('../../static/admin_monitor/monitor.js', import.meta.url), 'utf8');
    const start = source.indexOf('    const passwordWarning =');
    const end = source.indexOf('    async function request', start);
    const context = {};
    vm.runInNewContext(source.slice(start,end) + '\nthis.compare=compareAccounts;this.next=nextSortState;', context);
    const base = {severity:'normal',locked_out:null,events_today:1};
    const accounts = [
        {...base,account_name:'Zeta',account_sid:'z',success_events_today:1,failure_events_today:2,failures_last_hour:2,
            password_expiry:{status:'valid',days_remaining:87},last_authentication_at_utc:'2026-11-24T10:00:00Z',locked_out:1},
        {...base,account_name:'Alfa',account_sid:'a',success_events_today:30,failure_events_today:1,failures_last_hour:1,
            password_expiry:{status:'expired',expired_days:4},last_authentication_at_utc:'2026-11-26T10:00:00Z'},
        {...base,account_name:'Beta',account_sid:'b',success_events_today:10,failure_events_today:9,failures_last_hour:3,
            password_expiry:{status:'valid',days_remaining:1},last_authentication_at_utc:'2026-11-25T10:00:00Z',severity:'critical'},
        {...base,account_name:'Gama',account_sid:'c',success_events_today:0,failure_events_today:0,failures_last_hour:0,
            password_expiry:{status:'never_expires'},last_authentication_at_utc:null,events_today:0},
    ];
    const sorted = (key,direction) => [...accounts].sort((a,b)=>context.compare(a,b,key,direction)).map(a=>a.account_sid);
    assert.deepEqual(sorted('validity','asc'), ['a','b','z','c']);
    assert.deepEqual(sorted('validity','desc'), ['z','b','a','c']);
    assert.deepEqual(sorted('account','asc'), ['a','b','c','z']);
    assert.deepEqual(sorted('account','desc'), ['z','c','b','a']);
    assert.deepEqual(sorted('success','desc'), ['a','b','z','c']);
    assert.deepEqual(sorted('failures','desc'), ['b','z','a','c']);
    const originAccounts = [{...accounts[0],last_origin:'WS02'}, {...accounts[1],last_origin:'WS10'},
                            {...accounts[2],last_origin:'WS01'}, accounts[3]];
    assert.deepEqual([...originAccounts].sort((a,b)=>context.compare(a,b,'origin','asc')).map(a=>a.account_sid), ['b','z','a','c']);
    assert.deepEqual(sorted('status','asc'), ['z','a','b','c']);
    const unknown = {...accounts[3],password_expiry:{status:'unavailable'}};
    assert.ok(context.compare(unknown,accounts[0],'validity','asc')>0);
    assert.ok(context.compare(unknown,accounts[0],'validity','desc')>0);
    const first=context.next(null,null,'validity');
    assert.equal(first.direction,'desc');
    const second=context.next(first.key,first.direction,'validity');
    assert.equal(second.direction,'asc');
    const third=context.next(second.key,second.direction,'validity');
    assert.equal(third.key,null);
    assert.equal(third.direction,null);
    assert.equal(context.next('account','asc','success').direction,'desc');
    return {result:'OK',criteria:6,directions:2,covered:['validade','sucessos','falhas','alfabética','situação','origem','sem prazo ao final','ciclo decrescente/crescente/padrão']};
}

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
    const end = source.indexOf('    root.addEventListener(', start);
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

export async function runGlobalRefreshRegression() {
    const source=await readFile(new URL('../../static/admin_monitor/monitor.js',import.meta.url),'utf8');
    const start=source.indexOf('    async function refreshDirectory('), end=source.indexOf('    function detailRows(',start);
    const messages={hidden:true}, button={disabled:false,dataset:{fortiUrl:'/admin-logins?refresh=1&area=fortinet'},setAttribute:()=>{}};
    const panel={innerHTML:'previous',querySelector:()=>({dataset:{filter:'alerta'}})};
    const requests=[];
    let loads=0, initialized=0, polls=0, failFortinet=false;
    const context={Promise,encodeURIComponent,setTimeout:resolve=>resolve(),document:{querySelector:()=>({content:'synthetic'})},
        $:key=>({'#monitor-refresh':button,'#monitor-refresh-status':messages,'#panel-fortinet':panel})[key],
        request:async (path,options)=>{requests.push({path,method:options?.method});return options?.method==='POST'?{id:'request',status:'pending'}:{status:++polls===1?'running':'done'};},
        load:async()=>{loads++;return true;}, initializeFortinet:filter=>{assert.equal(filter,'alerta');initialized++;},
        fetch:async()=>({ok:!failFortinet,text:async()=>'fresh'}),
        DOMParser:class{parseFromString(){return {getElementById:()=>({innerHTML:'updated',dataset:{refreshErrors:'0'}})};}}};
    vm.runInNewContext('let refreshing=false,loading=false;\n'+source.slice(start,end)+'\nthis.refresh=refreshAll;',context);
    await Promise.all([context.refresh(),context.refresh()]);
    assert.equal(requests.filter(r=>r.method==='POST').length,1);
    assert.equal(loads,1);assert.equal(initialized,1);assert.equal(panel.innerHTML,'updated');
    assert.equal(button.disabled,false);assert.ok(messages.textContent.includes('AD: validade consultada'));
    failFortinet=true;
    await context.refresh();
    assert.equal(panel.innerHTML,'updated');assert.equal(button.disabled,false);
    assert.ok(messages.textContent.includes('Fortinet: não foi possível'));
    assert.equal(loads,2);
    return {result:'OK',covered:['duas abas por clique','clique duplo bloqueado','espera pelo worker','releitura do banco','filtro Fortinet preservado','falha parcial preserva dados','botão liberado ao concluir']};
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
    const sortHeaders = [...html.matchAll(/data-sort-header="([^"]+)"/g)]
        .map(match=>Object.assign(new Element(),{dataset:{sortHeader:match[1]}}));
    const sortButtons = [...html.matchAll(/data-sort-column="([^"]+)" data-sort-label="([^"]+)"/g)]
        .map(match=>Object.assign(new Element(),{dataset:{sortColumn:match[1],sortLabel:match[2]}}));
    root.querySelectorAll = selector => {
        if (selector === '[data-sort-header]') return sortHeaders;
        if (selector === '[data-sort-column]') return sortButtons;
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
        getElementById:get, querySelector:()=>null, createElement:() => new Element(), addEventListener:() => {} };
    let browserHref = baseUrl + '/admin-logins?area=ad' + (options.linkedAccount ? '&account=' + encodeURIComponent(options.linkedAccount === true ? sid : options.linkedAccount) : '');
    const location = {get href() { return browserHref; }, set href(value) { browserHref = new URL(value, browserHref).href; }};
    const context = vm.createContext({ window, document, URL, Date, AbortController, Event:class { constructor(type) { this.type = type; } },
        DOMParser:class { parseFromString(html) { return {getElementById:id=>id==='panel-fortinet'?{dataset:{refreshErrors:'0'},innerHTML:html.match(/<section id="panel-fortinet"[\s\S]*?>([\s\S]*?)<\/section>/)[1]}:null}; } },
        setTimeout:fn=>setTimeout(fn,0),
        location, history:{ replaceState:(_, __, url) => { location.href = String(url); } },
        setInterval: (fn, ms) => intervals.push({ fn, ms }),
        fetch: async (path, options) => {
            assert.ok(path.startsWith('/api/') || path === '/simulation' || path.startsWith('/admin-logins?'));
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
    if (options.passwordExpiry) {
        assert.ok(html.indexOf('data-sort-header="validity"') < html.indexOf('data-sort-header="status"'));
        for (const title of ['Senhas Expiradas','Falha de Acesso','Expira em breve']) {
            assert.ok(get('ad-metrics').innerHTML.includes(title));
        }
        const data = await (await fetch(baseUrl + '/api/admin-monitor/ad')).json();
        const expectedExpired = data.accounts.filter(a => a.password_expiry.status==='expired');
        assert.equal(expectedExpired.length, 2);
        await click('[data-ad-filter]', Object.assign(new Element(), {dataset:{adFilter:'expired'}}));
        assert.equal((get('ad-accounts').innerHTML.match(/data-sid=/g)||[]).length, expectedExpired.length);
        for (const account of expectedExpired) assert.ok(get('ad-accounts').innerHTML.includes(account.account_sid));
        assert.ok(get('ad-accounts').innerHTML.includes('password-validity expired'));
        assert.ok(get('ad-accounts').innerHTML.includes('colspan="7"'));
        await click('[data-ad-filter]', Object.assign(new Element(), {dataset:{adFilter:'warning'}}));
        assert.ok(get('ad-accounts').innerHTML.includes('14 Dias'));
        assert.ok(get('ad-accounts').innerHTML.includes('01 Dia'));
        await click('[data-ad-filter]', Object.assign(new Element(), {dataset:{adFilter:'all'}}));
        const sortButton = key=>sortButtons.find(button=>button.dataset.sortColumn===key);
        const clickSort = async key=>click('[data-sort-column]',sortButton(key));
        const visibleSids = () => [...get('ad-accounts').innerHTML.matchAll(/data-sid="([^"]+)"/g)].map(m=>m[1]);
        const defaultOrder = visibleSids();
        const header = sortHeaders.find(h=>h.dataset.sortHeader==='validity');
        await clickSort('validity');
        assert.equal(visibleSids()[0], data.accounts.find(a => a.password_expiry.days_remaining===14).account_sid);
        assert.equal(header.attrs['aria-sort'],'descending');
        assert.equal(sortButton('validity').querySelector('.sort-indicator').textContent,'↓');
        await clickSort('validity');
        const oldestExpired = expectedExpired.find(a => a.password_expiry.expired_days===4).account_sid;
        assert.equal(visibleSids()[0], oldestExpired);
        assert.equal(header.attrs['aria-sort'],'ascending');
        assert.equal(sortButton('validity').querySelector('.sort-indicator').textContent,'↑');
        await click('#monitor-refresh', get('monitor-refresh'));
        assert.equal(header.attrs['aria-sort'],'ascending');
        assert.equal(visibleSids()[0], oldestExpired);
        await click('[data-ad-filter]', Object.assign(new Element(), {dataset:{adFilter:'expired'}}));
        assert.equal(visibleSids().length, 2);
        assert.equal(visibleSids()[0], oldestExpired);
        await click('[data-ad-filter]', Object.assign(new Element(), {dataset:{adFilter:'all'}}));
        await clickSort('validity');
        assert.deepEqual(visibleSids(), defaultOrder);
        assert.equal(header.attrs['aria-sort'],'none');
        assert.equal(sortButton('validity').querySelector('.sort-indicator').textContent,'↕');
        await clickSort('account');
        assert.equal(sortHeaders.find(h=>h.dataset.sortHeader==='account').attrs['aria-sort'],'descending');
        await clickSort('success');
        assert.equal(sortHeaders.find(h=>h.dataset.sortHeader==='account').attrs['aria-sort'],'none');
        await clickSort('success');
        await clickSort('success');
        const css = await readFile(new URL('static/admin_monitor/monitor.css', rootPath), 'utf8');
        assert.ok(css.includes('--am-pink:#a61b65') && css.includes('--am-pink:#f4b1d4'));
    }
    assert.equal(sortButtons.length,6);
    assert.ok(!html.includes('id="ad-sort"'));
    assert.ok(!html.includes('Totais diários representam eventos recebidos.'));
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
        ['Contas Monitoradas','OK','Bloqueio','Falha de Acesso','Senhas Expiradas','Expira em breve','Sem Eventos']);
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
    assert.equal(new URL(context.location.href).searchParams.get('area'), 'fortinet');
    assert.ok(requests.includes(fortiUrl));
    assert.ok(requests.includes('/api/admin-monitor/ad-refresh'));
    assert.equal(get('monitor-refresh').disabled, false);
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
