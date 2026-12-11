(() => {
    'use strict';
    const root = document.getElementById('admin-monitor');
    if (!root) return;
    const $ = selector => root.querySelector(selector);
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let accounts = [], area = root.dataset.area, filter = 'all', expanded = null;
    let sortBy = null, sortDirection = null;
    let snapshot = null, historyOffset = 0, attention = [], detailVersion = 0, loading = false, refreshing = false;
    const linkedAccount = new URL(location.href).searchParams.get('account');
    let accountLinkOpened = false, overviewAnimated = false;
    const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
    const time = value => value ? new Date(value).toLocaleString('pt-BR', {timeZone:'America/Sao_Paulo'}) : 'Não informado';
    const passwordWarning = a => a.password_expiry?.status==='must_change' || (a.password_expiry?.status==='valid' && a.password_expiry.days_remaining<=14);
    const passwordExpired = a => a.password_expiry?.status==='expired';
    const accessStatus = a => a.locked_out===1 ? 'blocked' : a.access_data_available===false ? 'unavailable' : a.severity==='critical' ? 'critical' : a.severity==='warning' ? 'warning' : a.events_today===0 ? 'idle' : 'normal';
    const status = a => accessStatus(a)==='blocked' ? 'blocked' : passwordExpired(a) ? 'expired' : accessStatus(a)==='critical' ? 'critical' : accessStatus(a)==='warning' ? 'access-warning' : passwordWarning(a) ? 'warning' : accessStatus(a);
    const matchesFilter = (a,key) => key==='all' || (key==='expired' ? passwordExpired(a) : key==='warning' ? passwordWarning(a) : key==='critical' ? ['critical','warning'].includes(accessStatus(a)) : key==='normal' ? status(a)==='normal' : accessStatus(a)===key);
    const label = a => ({blocked:'Bloqueio registrado', critical:'Aviso crítico · falhas de acesso', 'access-warning':'Aviso preventivo de acesso', expired:'Senha expirada', warning:a.password_expiry?.status==='must_change'?'Troca de senha obrigatória':'Senha próxima do vencimento', unavailable:'Histórico de acesso indisponível na captura', idle:'Sem eventos hoje', normal:'Sem aviso na janela'})[status(a)];
    function daysText(days) {
        if(typeof days!=='number' || !Number.isFinite(days) || days<0) return '—';
        return `${String(Math.trunc(days)).padStart(2,'0')} ${days===1?'Dia':'Dias'}`;
    }
    function passwordLabel(a) {
        const p=a.password_expiry;
        if(!p || p.status==='not_checked') return '—';
        if(p.status==='unavailable') return 'Indisponível';
        if(p.status==='never_expires') return 'Não expira';
        if(p.status==='must_change') return 'Troca obrigatória';
        return p.status==='expired' ? p.expired_days===0?'Expirada hoje':`Expirada há ${daysText(p.expired_days)}` : daysText(p.days_remaining);
    }
    function passwordTitle(a) {
        const p=a.password_expiry;
        if(!p || p.status==='not_checked') return 'Validade ainda não consultada';
        return `${p.expires_at_utc?'Vencimento: '+time(p.expires_at_utc)+' · ':''}Última consulta válida: ${time(p.last_success_at_utc)}`;
    }

    const statusOrder = {blocked:0,expired:1,critical:2,'access-warning':2,warning:3,normal:4,idle:5,unavailable:6};
    const compareNames = (a,b) => String(a.account_name||'').localeCompare(String(b.account_name||''),'pt-BR',{sensitivity:'base',numeric:true}) || String(a.account_sid||'').localeCompare(String(b.account_sid||''));
    function sortValue(a,key) {
        if(key==='validity') {
            const p=a.password_expiry;
            if(p?.status==='valid' && Number.isFinite(p.days_remaining)) return p.days_remaining;
            if(p?.status==='expired' && Number.isFinite(p.expired_days)) return -p.expired_days;
            return null;
        }
        const fields={success:'success_events_today',failures:'failure_events_today'};
        if(fields[key]) return a.access_data_available===false?null:Number(a[fields[key]])||0;
        return statusOrder[status(a)];
    }
    function compareAccounts(a,b,key='status',direction='asc') {
        const factor=direction==='desc'?-1:1;
        if(key==='account') return factor*compareNames(a,b);
        if(key==='origin') {
            const left=String(a.last_origin||'').trim(),right=String(b.last_origin||'').trim();
            if(!left||!right) return left===right?compareNames(a,b):!left?1:-1;
            return factor*left.localeCompare(right,'pt-BR',{numeric:true,sensitivity:'base'})||compareNames(a,b);
        }
        const left=sortValue(a,key), right=sortValue(b,key);
        // Ausência de prazo/data fica ao final nas duas direções.
        if(left===null || right===null) return left===right?compareNames(a,b):left===null?1:-1;
        let result=left-right;
        if(result===0 && key==='validity') {
            const leftDate=Date.parse(a.password_expiry?.expires_at_utc);
            const rightDate=Date.parse(b.password_expiry?.expires_at_utc);
            if(Number.isFinite(leftDate) && Number.isFinite(rightDate)) result=leftDate-rightDate;
            else result=Number(passwordExpired(b))-Number(passwordExpired(a));
        }
        return factor*result || compareNames(a,b);
    }

    function nextSortState(key,direction,column) {
        if(key!==column) return {key:column,direction:'desc'};
        if(direction==='desc') return {key:column,direction:'asc'};
        return {key:null,direction:null};
    }
    function renderSortHeaders() {
        root.querySelectorAll('[data-sort-header]').forEach(header=>{
            const active=header.dataset.sortHeader.split(' ').includes(sortBy);
            header.setAttribute('aria-sort',active?(sortDirection==='desc'?'descending':'ascending'):'none');
        });
        root.querySelectorAll('[data-sort-column]').forEach(button=>{
            const active=button.dataset.sortColumn===sortBy;
            const current=active?(sortDirection==='desc'?'decrescente':'crescente'):'padrão';
            const next=active?(sortDirection==='desc'?'crescente':'padrão'):'decrescente';
            button.classList.toggle('active',active);
            button.querySelector('.sort-indicator').textContent=active?(sortDirection==='desc'?'↓':'↑'):'↕';
            button.title=`${button.dataset.sortLabel}: ordem ${current}. Clique para ordem ${next}.`;
            button.setAttribute('aria-label',button.title);
        });
    }

    async function request(url, options = {}) {
        const response = await fetch(url, {credentials:'same-origin', headers:{Accept:'application/json'}, ...options});
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Não foi possível consultar o monitoramento.');
        return data;
    }
    function blink() {
        attention.forEach(animation => animation.cancel()); attention = [];
        if (reduced.matches) return;
        root.querySelectorAll(area === 'ad' ? '.status-blocked .account-label' : '.device-card.alerta .device-header').forEach(element => {
            if (element.animate) attention.push(element.animate([{opacity:1},{opacity:.45,offset:.5},{opacity:1}], {duration:800,iterations:7,easing:'ease-in-out'}));
        });
    }
    async function disclose(element, open) {
        if (!element || reduced.matches || !element.animate) return;
        const expandedStyle = {height:element.getBoundingClientRect().height+'px', opacity:1};
        element.style.overflow = 'hidden';
        try { await element.animate(open ? [{height:'0px',opacity:0},expandedStyle] : [expandedStyle,{height:'0px',opacity:0}], {duration:open?240:180,easing:'ease-in-out'}).finished; }
        catch (_) { /* A troca de aba pode cancelar a animação. */ }
        finally { element.style.overflow = ''; }
    }
    function renderAccounts() {
        renderSortHeaders();
        const definitions = [
            ['all','Contas Monitoradas','','Todas as contas do escopo'],
            ['normal','OK','green','Contas sem avisos de acesso ou de validade'],
            ['blocked','Bloqueio','red','Bloqueio confirmado por evidência própria'],
            ['critical','Falha de Acesso','amber','Avisos preventivos ou críticos de falhas de acesso, sem bloqueio confirmado'],
            ['expired','Senhas Expiradas','purple','Contas com senha expirada'],
            ['warning','Expira em breve','pink','Senha vence em até 14 dias ou exige troca obrigatória'],
            ['idle','Sem Eventos','gray','Contas sem eventos de acesso hoje']
        ];
        const icons={all:'people',normal:'check-circle',blocked:'lock',critical:'shield-exclamation',expired:'calendar-x',warning:'hourglass-split',idle:'dash-circle'};
        $('#ad-metrics').innerHTML = definitions.map(([key,title,tone,hint]) => `<button type="button" class="ad-metric ${tone}" data-ad-filter="${key}" aria-pressed="${key===filter}" title="${escape(hint)}"><i class="bi bi-${icons[key]} metric-symbol" aria-hidden="true"></i><strong>${accounts.filter(a=>matchesFilter(a,key)).length}</strong><span>${title}</span></button>`).join('');
        const shown = accounts.filter(a=>matchesFilter(a,filter)).sort((a,b)=>compareAccounts(a,b,sortBy||'status',sortDirection||'asc'));
        $('#ad-count').textContent = `${shown.length} de ${accounts.length} contas`;
        $('#ad-accounts').innerHTML = shown.length ? shown.map(a => {
            const sid = escape(a.account_sid), state = status(a);
            return `<tr class="status-${state}" data-sid="${sid}"><td><button type="button" class="account-name" data-account="${sid}" aria-expanded="false" aria-controls="detail-${sid}">${escape(a.account_name)}</button><small>${escape(a.user_principal_name||'Conta monitorada do AD')}</small></td><td>${a.access_data_available===false?'—':a.success_events_today}</td><td>${a.access_data_available===false?'—<small>Histórico indisponível</small>':`${a.failure_events_today}<small>${a.failures_last_hour} na janela de 1h</small>`}</td><td>${escape(a.last_origin||'—')}</td><td class="validity-cell"><span class="password-validity ${passwordExpired(a)?'expired':a.password_expiry?.status==='must_change'?'must-change':passwordWarning(a)?'attention':''}" title="${escape(passwordTitle(a))}">${escape(passwordLabel(a))}</span></td><td><strong class="account-label">${escape(label(a))}</strong><small>${a.lockout_state_at_utc ? 'Estado registrado: '+escape(time(a.lockout_state_at_utc)) : escape(a.last_authentication_at_utc?'Último evento: '+time(a.last_authentication_at_utc):'Aguardando atividade')}</small></td><td><button type="button" class="expand-account" data-account="${sid}" aria-expanded="false" aria-controls="detail-${sid}" aria-label="Expandir detalhes de ${escape(a.account_name)}"><span aria-hidden="true">▾</span></button></td></tr><tr class="account-detail" id="detail-${sid}" hidden><td colspan="7"><div class="account-detail-inner" tabindex="0" role="region" aria-label="Detalhes de ${escape(a.account_name)}"></div></td></tr>`;
        }).join('') : '<tr><td colspan="7" class="monitor-empty">Nenhuma conta corresponde ao filtro selecionado.</td></tr>';
    }
    function renderOverview(animate = false) {
        const motion = animate && !reduced.matches;
        const chart = $('#ad-monthly-chart');
        if (!chart || !$('#ad-expired-list') || !$('#ad-blocked-list')) return;
        for (const [key, predicate] of [['expired',passwordExpired],['blocked',a=>a.locked_out===1]]) {
            const items=accounts.filter(predicate).sort(compareNames);
            $('#ad-'+key+'-count').textContent=String(items.length);
            $('#ad-'+key+'-count').dataset && ($('#ad-'+key+'-count').dataset.countTo=String(items.length));
            $('#ad-'+key+'-list').innerHTML=items.length ? items.slice(0,3).map((a,index)=>`<button type="button" class="ad-summary-account${motion?' ad-account-enter':''}" style="animation-delay:${index*600}ms" data-overview-account="${escape(a.account_sid)}"><i class="ad-legend-dot ${key==='expired'?'purple':'red'}" aria-hidden="true"></i>${escape(a.account_name)}</button>`).join('') : '<span class="ad-summary-empty">Nenhuma conta</span>';
            if(items.length>3) $('#ad-'+key+'-list').innerHTML += `<span class="ad-summary-more">+${items.length-3} Contas...</span>`;
        }
        const summary = snapshot?.monthly_summary;
        const rankingNode=$('#ad-account-ranking'), ranking=summary?.account_ranking;
        if(rankingNode) {
            if($('#ad-ranking-month')) $('#ad-ranking-month').textContent=ranking?.month?`· ${ranking.month.slice(5)}/${ranking.month.slice(0,4)}`:'';
            const rows=ranking?.accounts||[], peak=Math.max(1,...rows.map(row=>row.total));
            rankingNode.innerHTML=!ranking?'Ranking indisponível nesta captura.':!rows.length?'<span class="ad-summary-empty">Nenhum alerta neste mês</span>':rows.map(row=>{
                const description=`${row.account_name}: ${row.total} alertas; ${row.access} de acesso, ${row.lockouts} de bloqueio, ${row.expired} de senha expirada`;
                return `<button type="button" class="ad-ranking-row" data-overview-account="${escape(row.account_sid)}" aria-label="${escape(description)}" title="${escape(description)}"><span class="ad-ranking-label">${escape(row.account_name)}<strong>${row.total}</strong></span><span class="ad-ranking-track"><span class="ad-ranking-bar${motion?' ad-bar-enter':''}" style="width:${row.total/peak*100}%">${[['access','amber'],['lockouts','red'],['expired','purple']].filter(([key])=>row[key]>0).map(([key,tone])=>`<span class="${tone}" style="flex:${row[key]}">${row[key]}</span>`).join('')}</span></span></button>`;
            }).join('');
        }
        if(!summary?.months) { chart.textContent='Resumo mensal indisponível nesta captura.'; return; }
        const maximum = Math.max(1,...summary.months.map(m=>m.access+m.lockouts+m.expired));
        chart.innerHTML = summary.months.map(m => {
            const total=m.access+m.lockouts+m.expired;
            const description=`${m.month}: ${total} alertas; ${m.access} de acesso, ${m.lockouts} de bloqueio, ${m.expired} de senha expirada`;
            const segments=[['access','amber'],['lockouts','red'],['expired','purple']].filter(([key])=>m[key]>0);
            return `<div class="ad-month" role="img" aria-label="${escape(description)}" title="${escape(description)}"><strong data-count-to="${total}" aria-hidden="true">${total}</strong><div class="ad-bar-track"><div class="ad-bar${motion?' ad-bar-enter':''}" style="height:${Math.max(0,total/maximum*100)}%;min-height:${segments.length*22}px">${segments.map(([key,tone])=>`<span class="${tone}" style="flex:${m[key]}"><b data-count-to="${m[key]}" aria-hidden="true">${m[key]}</b></span>`).join('')}</div></div><span>${m.month.slice(5)}/${m.month.slice(2,4)}</span></div>`;
        }).join('');

        if (motion) {
            const counters=Array.from(root.querySelectorAll('.ad-overview [data-count-to]'));
            const started=performance.now();
            const tick=now=>{
                const progress=Math.min(1,(now-started)/1800), eased=1-Math.pow(1-progress,3);
                counters.forEach(node=>{node.textContent=String(Math.round(Number(node.dataset.countTo)*eased));});
                if(progress<1) requestAnimationFrame(tick);
            };
            counters.forEach(node=>{node.textContent='0';});
            requestAnimationFrame(tick);
        }

    }
    function renderHistory(alerts, append = false) {
        if (!append) $('#ad-history').replaceChildren();
        if (!alerts.length && !append) $('#ad-history').innerHTML = snapshot?.alerts_available===false?'<div class="monitor-empty">Histórico de alertas indisponível no esquema capturado.</div>':'<div class="monitor-empty">Nenhum alerta registrado.</div>';
        alerts.forEach(alert => {
            const entry = document.createElement('article'); entry.className = 'history-item '+alert.severity;
            entry.innerHTML = `<span class="history-dot" aria-hidden="true"></span><div><strong>${escape(alert.title)}</strong><small>${escape(alert.member_label)}${alert.group_name?' · '+escape(alert.group_name):''} · ${alert.event_id?'Evento '+alert.event_id:'Consulta ao AD'}</small><details><summary>Detalhes do registro</summary><pre>${escape(alert.message)}</pre></details></div><time>${escape(time(alert.occurred_at_utc))}</time>`;
            $('#ad-history').append(entry);
        });
        $('#ad-history-count').textContent = `${historyOffset} registros exibidos`;
    }
    async function load(animate = false) {
        if (loading) return;
        loading = true; $('#monitor-refresh').disabled = true;
        $('#ad-message').textContent = snapshot ? '' : 'Carregando monitoramento…';
        try {
            const data = await request(root.dataset.api);
            snapshot = data; accounts = data.accounts || []; expanded = null; detailVersion++;
            renderAccounts(); renderOverview(!overviewAnimated); overviewAnimated=true; historyOffset = data.alerts.length; renderHistory(data.alerts);
            $('#ad-more').hidden = !data.has_more;
            $('#ad-message').textContent = data.enabled ? (data.health_message || '') : 'O AlertAD ainda não está habilitado nesta instalação. Configure a origem do banco para consultar as contas.';
            $('#ad-updated').textContent = data.updated_at_utc ? 'Atualizado em '+time(data.updated_at_utc)+' · Brasília' : 'Origem não configurada';
            $('#ad-mode').textContent = data.status?.database_mode==='dry_run' ? 'Homologação · sem envio de mensagens' : '';
            window.dispatchEvent(new Event('sentinel:notifications-refresh'));
            const select = $('#simulation-account');
            if (select) {
                const selected = select.value;
                select.innerHTML = accounts.map(a=>`<option value="${escape(a.account_sid)}">${escape(a.account_name)}</option>`).join('');
                if (accounts.some(a=>a.account_sid===selected)) select.value=selected;
            }
            if (animate) blink();
            if (linkedAccount && !accountLinkOpened) {
                accountLinkOpened = true;
                if (accounts.some(account => account.account_sid === linkedAccount)) {
                    await toggleAccount(linkedAccount);
                    alignAccount(linkedAccount);
                    details.querySelector('.account-detail-inner').focus({preventScroll:true});
                } else {
                    $('#ad-message').textContent = 'A conta desta notificação não está no escopo ativo do monitoramento.';
                }
            }
            return true;
        } catch (error) { $('#ad-message').textContent = error.message+' Os dados exibidos anteriormente não foram atualizados.';return false; }
        finally { loading = false; $('#monitor-refresh').disabled = refreshing; }
    }
    async function refreshDirectory() {
        try {
            const token=document.querySelector('meta[name="csrf-token"]')?.content || '';
            let result=await request('/api/admin-monitor/ad-refresh',{method:'POST',headers:{Accept:'application/json','X-CSRFToken':token}});
            if(result.status==='disabled') return 'AD: monitoramento não habilitado.';
            if(result.status==='offline') return 'AD: captura offline relida, sem nova consulta ao Rigel.';
            if(result.status==='unavailable') throw new Error(result.message || 'AD: worker indisponível para consulta extra.');
            if(result.reused && result.status==='done') return 'AD: consulta recente reutilizada. Para consultar outra vez, aguarde 30 segundos desde o pedido anterior.';
            const polls=Math.max(60,Math.min(450,Math.ceil(Number(result.poll_timeout_seconds||120)/2)));
            for(let attempt=0;attempt<polls && ['pending','running'].includes(result.status);attempt++) {
                await new Promise(resolve=>setTimeout(resolve,2000));
                result=await request('/api/admin-monitor/ad-refresh/'+encodeURIComponent(result.id));
            }
            if(result.status==='done') return 'AD: validade consultada; dados e notificações atualizados.';
            if(result.status==='partial') throw new Error('AD: consulta concluída com contas indisponíveis; confira os registros.');
            throw new Error('AD: o worker ainda não confirmou a conclusão. O pedido não foi reenviado.');
        } finally {
            // Somente relê eventos/histórico: não reprocessa logins nem agenda mensagens.
            if(!await load()) throw new Error('AD: não foi possível atualizar os dados em tela. Confira o estado do pedido antes de tentar novamente.');
        }
    }
    async function refreshFortinet() {
        const panel=$('#panel-fortinet');
        const selected=panel.querySelector('.stat-card.active')?.dataset.filter || 'total';
        const response=await fetch($('#monitor-refresh').dataset.fortiUrl,{credentials:'same-origin',cache:'no-store'});
        if(!response.ok) throw new Error('Fortinet: não foi possível atualizar a consulta.');
        const page=new DOMParser().parseFromString(await response.text(),'text/html');
        const updated=page.getElementById('panel-fortinet');
        if(!updated) throw new Error('Fortinet: resposta inválida; os dados anteriores foram preservados.');
        panel.innerHTML=updated.innerHTML;
        initializeFortinet(selected);
        if(Number(updated.dataset.refreshErrors)>0) return 'Fortinet: consulta concluída com falhas; confira os dispositivos e a conexão com os coletores.';
        return 'Fortinet: consulta concluída; confira a disponibilidade indicada nos dispositivos.';
    }
    async function refreshAll() {
        if(refreshing || loading) return;
        refreshing=true;
        const button=$('#monitor-refresh'), message=$('#monitor-refresh-status');
        button.disabled=true;button.setAttribute('aria-busy','true');message.hidden=false;
        message.textContent='Atualizando AD e Fortinet. A consulta extra não gera mensagens.';
        try {
            const results=await Promise.allSettled([refreshDirectory(),refreshFortinet()]);
            message.textContent=results.map(result=>result.status==='fulfilled'?result.value:result.reason.message).join(' ');
        } finally {
            refreshing=false;button.disabled=loading;button.setAttribute('aria-busy','false');
        }
    }
    function detailRows(items, columns) {
        return items.map(item=>'<tr>'+columns.map(c=>{
            const value = c[1](item);
            return '<td>'+(c[2]==='authentication-result'?authenticationResult(value):escape(value))+'</td>';
        }).join('')+'</tr>').join('');
    }
    function detailTable(items, columns) {
        if (!items.length) return '<p class="monitor-meta">Nenhum registro encontrado.</p>';
        return `<div class="monitor-table-scroll"><table class="monitor-table"><thead><tr>${columns.map(c=>'<th>'+escape(c[0])+'</th>').join('')}</tr></thead><tbody>${detailRows(items, columns)}</tbody></table></div>`;
    }
    function appendDetailTable(container, items, columns) {
        const body = container.querySelector('tbody');
        if (body) body.insertAdjacentHTML('beforeend', detailRows(items, columns));
        else container.innerHTML = detailTable(items, columns);
    }
    function authenticationResult(outcome) {
        const states = {
            success:['success','<path d="m7.5 12.5 3 3 6-7"/>','Sucesso'],
            failure:['failure','<path d="m9 9 6 6m0-6-6 6"/>','Falha'],
            negotiation:['negotiation','<circle cx="8" cy="12" r=".8"/><circle cx="12" cy="12" r=".8"/><circle cx="16" cy="12" r=".8"/>','Etapa de autenticação'],
        };
        const [tone, icon, text] = Object.hasOwn(states, outcome)
            ? states[outcome] : ['unknown','<path d="M10 9a2 2 0 0 1 4 0c0 1.5-2 1.5-2 3"/><circle cx="12" cy="15.5" r=".5"/>','Não informado'];
        return `<span class="auth-result ${tone}"><svg class="auth-result-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/>${icon}</svg><span>${text}</span></span>`;
    }
    async function loadDetail(sid, offset = 0) {
        const version = ++detailVersion;
        const row = document.getElementById('detail-'+sid), inner = row.querySelector('.account-detail-inner');
        try {
            const data = await request(root.dataset.api+'/'+encodeURIComponent(sid)+'?offset='+offset);
            if (expanded!==sid || detailVersion!==version) return;
            const a = accounts.find(a=>a.account_sid===sid);
            const lockKinds = {'4740':'Bloqueio registrado','4767':'Desbloqueio explícito',ad_unlocked:'Desbloqueio confirmado por consulta',ad_locked:'Bloqueio confirmado por consulta',ad_unavailable:'Verificação indisponível',out_of_scope:'Conta retirada do escopo'};
            if (offset===0) {
                inner.innerHTML = `<h4>${escape(a.account_name)} · ${escape(label(a))}</h4><div class="detail-meta"><span>Última autenticação: ${escape(time(a.last_authentication_at_utc))}</span><span>Próxima verificação: ${escape(time(a.next_check_at_utc))}</span><span>Última consulta ao AD: ${escape(time(a.checked_at_utc))}</span>${a.check_error?'<span>Confirmação pendente: '+escape(a.check_error)+'</span>':''}</div><p class="monitor-note">${a.access_data_available===false?'Histórico de acesso indisponível nesta captura.':`${a.after_lockout_events_today} eventos de falha após bloqueio registrado hoje. A última evidência de bloqueio pode não representar o estado atual. Sinais: ${escape((a.signals||[]).join(', ')||'nenhum sinal adicional')}.`}</p><div class="detail-section"><h5>Bloqueios e verificações</h5><div class="detail-lockouts"></div><h5>Autenticações</h5><div class="detail-auth"></div></div><button type="button" class="detail-more" data-detail-more="${escape(sid)}" data-offset="20" hidden>Mostrar mais registros da conta</button>`;
                const meta=inner.querySelector('.detail-meta'); if(meta) inner.append(meta);
                const note=inner.querySelector('.monitor-note'); if(note) inner.append(note);
            }
            if(data.lockouts_available===false) inner.querySelector('.detail-lockouts').textContent='Histórico de bloqueios indisponível no esquema capturado.';
            else appendDetailTable(inner.querySelector('.detail-lockouts'), data.lockouts,[['Horário',e=>time(e.occurred_at_utc)],['Registro',e=>lockKinds[e.kind]||e.kind],['Fonte',e=>e.source_server||'—']]);
            if(data.authentications_available===false) inner.querySelector('.detail-auth').textContent='Autenticações indisponíveis no esquema capturado.';
            else appendDetailTable(inner.querySelector('.detail-auth'), data.authentications,[['Horário',e=>time(e.occurred_at_utc)],['Evento',e=>e.event_id],['Resultado',e=>e.outcome,'authentication-result'],['Origem',e=>e.ip_address||e.workstation||e.source_computer],['Código',e=>[e.status,e.substatus].filter(Boolean).join(' / ')||'—']]);
            const more = inner.querySelector('.detail-more'); more.hidden = !data.has_more; more.dataset.offset = String(offset+20); more.disabled=false;
        } catch (error) { if (expanded===sid) inner.textContent=error.message; }
    }
    async function toggleAccount(sid) {
        if (expanded) {
            const old = expanded, oldRow = document.getElementById('detail-'+old);
            expanded=null; detailVersion++;
            root.querySelectorAll('[data-account="'+old+'"]').forEach(b=>{b.setAttribute('aria-expanded','false');if(b.classList.contains('expand-account')){b.querySelector('span').textContent='▾';b.setAttribute('aria-label','Expandir detalhes');}});
            await disclose(oldRow.querySelector('.account-detail-inner'), false); oldRow.hidden=true;
            if (old===sid) return;
        }
        expanded=sid;
        const row=document.getElementById('detail-'+sid); if(!row) return;
        row.hidden=false; row.querySelector('.account-detail-inner').textContent='Carregando detalhes…';
        root.querySelectorAll('[data-account="'+sid+'"]').forEach(b=>{b.setAttribute('aria-expanded','true');if(b.classList.contains('expand-account')){b.querySelector('span').textContent='▴';b.setAttribute('aria-label','Recolher detalhes');}});
        await disclose(row.querySelector('.account-detail-inner'),true);
        if (expanded===sid) await loadDetail(sid);
    }
    function alignAccount(sid) {
        if (expanded !== sid) return;
        const target=Array.from(root.querySelectorAll('[data-account]')).find(button=>button.dataset.account===sid);
        const row=target?.closest('tr');
        target?.focus({preventScroll:true});
        row?.scrollIntoView({block:'start',behavior:reduced.matches?'auto':'smooth'});
    }
    async function openSummaryAccount(sid) {
        if (!accounts.some(account=>account.account_sid===sid)) return;
        filter='all'; expanded=null; detailVersion++;
        renderAccounts();
        await toggleAccount(sid);
        alignAccount(sid);
    }
    async function changeArea(next) {
        area=next;
        root.querySelectorAll('[role="tab"]').forEach(b=>{const selected=b.dataset.area===area;b.setAttribute('aria-selected',String(selected));b.tabIndex=selected?0:-1;});
        $('#panel-fortinet').hidden=area!=='fortinet'; $('#panel-ad').hidden=area!=='ad';
        const url=new URL(location.href);url.searchParams.set('area',area);history.replaceState(null,'',url);
        const panel=$('#panel-'+area);if(area!=='ad'&&!reduced.matches&&panel.animate) panel.animate([{opacity:.3,transform:'translateY(5px)'},{opacity:1,transform:'translateY(0)'}],{duration:220});
        if(area==='ad') await load(true);
        else blink();
    }
    root.addEventListener('click',async event=>{
        const sort=event.target.closest('[data-sort-column]');
        if(sort){const next=nextSortState(sortBy,sortDirection,sort.dataset.sortColumn);sortBy=next.key;sortDirection=next.direction;expanded=null;detailVersion++;renderAccounts();return;}
        const tab=event.target.closest('[role="tab"]');if(tab){await changeArea(tab.dataset.area);return;}
        const overview=event.target.closest('[data-overview-account]');if(overview){await openSummaryAccount(overview.dataset.overviewAccount);return;}
        const metric=event.target.closest('[data-ad-filter]');if(metric){filter=metric.dataset.adFilter;expanded=null;detailVersion++;renderAccounts();return;}
        const account=event.target.closest('[data-account]');if(account){await toggleAccount(account.dataset.account);return;}
        const device=event.target.closest('[data-toggle-device]');if(device){await window.toggleCard(device.dataset.toggleDevice);return;}
        const detailMore=event.target.closest('[data-detail-more]');if(detailMore){detailMore.disabled=true;await loadDetail(detailMore.dataset.detailMore,Number(detailMore.dataset.offset));return;}
        if(event.target.closest('#monitor-refresh')){await refreshAll();return;}
        const simulation=event.target.closest('[data-simulation]');
        if(simulation){simulation.disabled=true;try{await request('/simulation',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:simulation.dataset.simulation,sid:$('#simulation-account').value})});await load(true);}catch(error){$('#ad-message').textContent=error.message;}finally{simulation.disabled=false;}}
    });
    $('#ad-more').addEventListener('click',async()=>{
        const button=$('#ad-more');button.disabled=true;
        try{const data=await request(root.dataset.api+'?offset='+historyOffset);historyOffset+=data.alerts.length;renderHistory(data.alerts,true);button.hidden=!data.has_more;}
        catch(error){$('#ad-message').textContent=error.message;}finally{button.disabled=false;}
    });
    root.addEventListener('keydown',event=>{
        if(event.key==='Escape'&&expanded)toggleAccount(expanded);
        const device=event.target.closest('[data-toggle-device]');
        if(device&&['Enter',' '].includes(event.key)){event.preventDefault();window.toggleCard(device.dataset.toggleDevice);}
        const tab=event.target.closest('[role="tab"]');
        if(tab&&['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){event.preventDefault();const next=(event.key==='Home'?'fortinet':event.key==='End'?'ad':area==='ad'?'fortinet':'ad');$('#tab-'+next).focus();changeArea(next);}
    });
    // Mantém os detalhes abertos durante consulta; a atualização manual continua disponível.
    setInterval(()=>{if(area==='ad'&&!document.hidden&&!expanded&&!refreshing)load();},30000);
    function initializeFortinet(selected='total') {
    root.querySelectorAll('.stat-card[data-filter]').forEach(card=>{
        const apply=()=>{const key=card.dataset.filter;root.querySelectorAll('.device-card').forEach(device=>{const states=(device.dataset.state||'').split(/\s+/);device.hidden=!(key==='total'||states.includes(key));});root.querySelectorAll('.stat-card').forEach(c=>{c.classList.toggle('active',c===card);c.setAttribute('aria-pressed',String(c===card));});};
        card.addEventListener('click',apply);
        if(card.dataset.filter===selected) apply();
    });
    window.toggleCard=async id=>{const body=document.getElementById('body-'+id),icon=document.getElementById('icon-'+id);if(!body)return;const open=body.style.display==='none';if(open)body.style.display='';await disclose(body,open);if(!open)body.style.display='none';if(icon)icon.textContent=open?'▴':'▾';const header=root.querySelector('[data-toggle-device="'+id+'"]');if(header)header.setAttribute('aria-expanded',String(open));};
    root.querySelectorAll('[data-toggle-device]').forEach(header=>{const id=header.dataset.toggleDevice,body=document.getElementById('body-'+id),icon=document.getElementById('icon-'+id),open=body.style.display!=='none';header.setAttribute('aria-expanded',String(open));if(icon){icon.className='device-toggle ms-2';icon.textContent=open?'▴':'▾';}});
    }
    initializeFortinet();
    changeArea(area);
})();
