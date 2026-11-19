(() => {
    'use strict';
    const root = document.getElementById('admin-monitor');
    if (!root) return;
    const $ = selector => root.querySelector(selector);
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let accounts = [], area = root.dataset.area, filter = 'all', expanded = null;
    let snapshot = null, historyOffset = 0, attention = [], detailVersion = 0, loading = false;
    const linkedAccount = new URL(location.href).searchParams.get('account');
    let accountLinkOpened = false;
    const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
    const time = value => value ? new Date(value).toLocaleString('pt-BR', {timeZone:'America/Sao_Paulo'}) : 'Não informado';
    const status = a => a.locked_out === 1 ? 'blocked' : a.severity === 'critical' ? 'critical' : a.severity === 'warning' ? 'warning' : a.events_today === 0 ? 'idle' : 'normal';
    const label = a => ({blocked:'Bloqueio registrado', critical:'Aviso crítico · bloqueio não confirmado', warning:'Aviso preventivo', idle:'Sem eventos hoje', normal:'Sem aviso na janela'})[status(a)];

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
        const definitions = [['all','Contas Monitoradas',''],['normal','OK','green'],['blocked','Bloqueio','purple'],['critical','Avisos Críticos','red'],['warning','Aviso Preventivo','amber'],['idle','Sem eventos','gray']];
        $('#ad-metrics').innerHTML = definitions.map(([key,title,tone]) => `<button type="button" class="ad-metric ${tone}" data-ad-filter="${key}" aria-pressed="${key===filter}"><strong>${key==='all'?accounts.length:accounts.filter(a=>status(a)===key).length}</strong><span>${title}</span></button>`).join('');
        const order = {blocked:0,critical:1,warning:2,normal:3,idle:4};
        const shown = accounts.filter(a=>filter==='all'||status(a)===filter).sort((a,b)=>order[status(a)]-order[status(b)]||a.account_name.localeCompare(b.account_name));
        $('#ad-count').textContent = `${shown.length} de ${accounts.length} contas`;
        $('#ad-accounts').innerHTML = shown.length ? shown.map(a => {
            const sid = escape(a.account_sid), state = status(a);
            return `<tr class="status-${state}" data-sid="${sid}"><td><button type="button" class="account-name" data-account="${sid}" aria-expanded="false" aria-controls="detail-${sid}">${escape(a.account_name)}</button><small>${escape(a.user_principal_name||'Conta monitorada do AD')}</small></td><td>${a.success_events_today}</td><td>${a.failure_events_today}<small>${a.failures_last_hour} na janela de 1h</small></td><td>${escape(a.last_origin||'—')}</td><td><strong class="account-label">${escape(label(a))}</strong><small>${a.lockout_state_at_utc ? 'Estado registrado: '+escape(time(a.lockout_state_at_utc)) : escape(a.last_authentication_at_utc?'Último evento: '+time(a.last_authentication_at_utc):'Aguardando atividade')}</small></td><td><button type="button" class="expand-account" data-account="${sid}" aria-expanded="false" aria-controls="detail-${sid}" aria-label="Expandir detalhes de ${escape(a.account_name)}"><span aria-hidden="true">▾</span></button></td></tr><tr class="account-detail" id="detail-${sid}" hidden><td colspan="6"><div class="account-detail-inner" tabindex="0" role="region" aria-label="Detalhes de ${escape(a.account_name)}"></div></td></tr>`;
        }).join('') : '<tr><td colspan="6" class="monitor-empty">Nenhuma conta corresponde ao filtro selecionado.</td></tr>';
    }
    function renderHistory(alerts, append = false) {
        if (!append) $('#ad-history').replaceChildren();
        if (!alerts.length && !append) $('#ad-history').innerHTML = '<div class="monitor-empty">Nenhum alerta registrado.</div>';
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
            renderAccounts(); historyOffset = data.alerts.length; renderHistory(data.alerts);
            $('#ad-more').hidden = !data.has_more;
            $('#ad-message').textContent = data.enabled ? '' : 'O AlertAD ainda não está habilitado nesta instalação. Configure a origem do banco para consultar as contas.';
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
                    const details = document.getElementById('detail-' + linkedAccount);
                    details.scrollIntoView({block:'nearest', behavior:reduced.matches?'auto':'smooth'});
                    details.querySelector('.account-detail-inner').focus({preventScroll:true});
                } else {
                    $('#ad-message').textContent = 'A conta desta notificação não está no escopo ativo do monitoramento.';
                }
            }
        } catch (error) { $('#ad-message').textContent = error.message+' Os dados exibidos anteriormente não foram atualizados.'; }
        finally { loading = false; $('#monitor-refresh').disabled = false; }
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
                inner.innerHTML = `<h4>${escape(a.account_name)} · ${escape(label(a))}</h4><div class="detail-meta"><span>Última autenticação: ${escape(time(a.last_authentication_at_utc))}</span><span>Próxima verificação: ${escape(time(a.next_check_at_utc))}</span><span>Última consulta ao AD: ${escape(time(a.checked_at_utc))}</span>${a.check_error?'<span>Confirmação pendente: '+escape(a.check_error)+'</span>':''}</div><p class="monitor-note">${a.after_lockout_events_today} eventos de falha após bloqueio registrado hoje. A última evidência de bloqueio pode não representar o estado atual. Sinais: ${escape((a.signals||[]).join(', ')||'nenhum sinal adicional')}.</p><div class="detail-section"><h5>Bloqueios e verificações</h5><div class="detail-lockouts"></div><h5>Autenticações</h5><div class="detail-auth"></div></div><button type="button" class="detail-more" data-detail-more="${escape(sid)}" data-offset="20" hidden>Mostrar mais registros da conta</button>`;
            }
            appendDetailTable(inner.querySelector('.detail-lockouts'), data.lockouts,[['Horário',e=>time(e.occurred_at_utc)],['Registro',e=>lockKinds[e.kind]||e.kind],['Fonte',e=>e.source_server||'—']]);
            appendDetailTable(inner.querySelector('.detail-auth'), data.authentications,[['Horário',e=>time(e.occurred_at_utc)],['Evento',e=>e.event_id],['Resultado',e=>e.outcome,'authentication-result'],['Origem',e=>e.ip_address||e.workstation||e.source_computer],['Código',e=>[e.status,e.substatus].filter(Boolean).join(' / ')||'—']]);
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
    async function changeArea(next) {
        area=next;
        root.querySelectorAll('[role="tab"]').forEach(b=>{const selected=b.dataset.area===area;b.setAttribute('aria-selected',String(selected));b.tabIndex=selected?0:-1;});
        $('#panel-fortinet').hidden=area!=='fortinet'; $('#panel-ad').hidden=area!=='ad';
        const url=new URL(location.href);url.searchParams.set('area',area);history.replaceState(null,'',url);
        const panel=$('#panel-'+area);if(!reduced.matches&&panel.animate) panel.animate([{opacity:.3,transform:'translateY(5px)'},{opacity:1,transform:'translateY(0)'}],{duration:220});
        if(area==='ad') await load(true);
        else blink();
    }
    root.addEventListener('click',async event=>{
        const tab=event.target.closest('[role="tab"]');if(tab){await changeArea(tab.dataset.area);return;}
        const metric=event.target.closest('[data-ad-filter]');if(metric){filter=metric.dataset.adFilter;expanded=null;detailVersion++;renderAccounts();return;}
        const account=event.target.closest('[data-account]');if(account){await toggleAccount(account.dataset.account);return;}
        const device=event.target.closest('[data-toggle-device]');if(device){await window.toggleCard(device.dataset.toggleDevice);return;}
        const detailMore=event.target.closest('[data-detail-more]');if(detailMore){detailMore.disabled=true;await loadDetail(detailMore.dataset.detailMore,Number(detailMore.dataset.offset));return;}
        if(event.target.closest('#monitor-refresh')){if(area==='ad')await load();else location.href=$('#monitor-refresh').dataset.fortiUrl;return;}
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
    setInterval(()=>{if(area==='ad'&&!document.hidden&&!expanded)load();},30000);
    root.querySelectorAll('.stat-card[data-filter]').forEach(card=>{
        const apply=()=>{const key=card.dataset.filter;root.querySelectorAll('.device-card').forEach(device=>{const states=(device.dataset.state||'').split(/\s+/);device.hidden=!(key==='total'||states.includes(key));});root.querySelectorAll('.stat-card').forEach(c=>{c.classList.toggle('active',c===card);c.setAttribute('aria-pressed',String(c===card));});};
        card.addEventListener('click',apply);
    });
    window.toggleCard=async id=>{const body=document.getElementById('body-'+id),icon=document.getElementById('icon-'+id);if(!body)return;const open=body.style.display==='none';if(open)body.style.display='';await disclose(body,open);if(!open)body.style.display='none';if(icon)icon.textContent=open?'▴':'▾';const header=root.querySelector('[data-toggle-device="'+id+'"]');if(header)header.setAttribute('aria-expanded',String(open));};
    root.querySelectorAll('[data-toggle-device]').forEach(header=>{const id=header.dataset.toggleDevice,body=document.getElementById('body-'+id),icon=document.getElementById('icon-'+id),open=body.style.display!=='none';header.setAttribute('aria-expanded',String(open));if(icon){icon.className='device-toggle ms-2';icon.textContent=open?'▴':'▾';}});
    changeArea(area);
})();
