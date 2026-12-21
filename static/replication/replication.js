(() => {
    'use strict';
    const data = JSON.parse(document.getElementById('replication-data').textContent);
    const search = document.getElementById('replication-search');
    const section = document.getElementById('replication-section');
    const state = document.getElementById('replication-state');
    const labels = {ok: 'Sem falhas', problem: 'Falhas / alerta', unknown: 'Inconclusivo'};
    const icons = {ok: 'bi-check-circle text-success', problem: 'bi-exclamation-triangle text-danger', unknown: 'bi-question-circle text-secondary'};
    const originOnlyControllers = new Set(['mintaka', 'shaula', 'sirius']);
    function displayHost(name) {
        const short = (name || '').replace(/\.galaxia\.local$/i, '').toLocaleLowerCase();
        return short ? short[0].toLocaleUpperCase() + short.slice(1) : 'Não informado';
    }
    function statusIcon(ok, message) {
        const status = document.createElement('span');
        status.className = 'replication-status ' + (ok ? 'is-ok' : 'is-error');
        const dot = document.createElement('span');
        dot.className = 'replication-status-dot';
        dot.setAttribute('aria-hidden', 'true');
        status.append(dot);
        status.tabIndex = 0;
        status.dataset.tooltip = message;
        status.setAttribute('role', 'img');
        status.setAttribute('aria-label', message);
        return status;
    }
    // Classify each full controller across both sections, matching the counters.
    const controllerStates = new Map();
    for (const row of data.rows) {
        const key = row.name.toLowerCase();
        const previous = controllerStates.get(key);
        if (!previous || row.state === 'problem' || (previous === 'ok' && row.state === 'unknown')) controllerStates.set(key, row.state);
    }
    const groups = new Map();
    const expanded = new Set();
    for (const row of data.rows) {
        const key = row.name.toLowerCase();
        if (!groups.has(key)) groups.set(key, {name: row.name, rows: [], detail: null});
        groups.get(key).rows.push(row);
    }
    for (const detail of document.querySelectorAll('template[data-controller-detail]')) {
        const key = detail.dataset.controllerDetail;
        if (!groups.has(key)) groups.set(key, {name: key, rows: [], detail: null});
        groups.get(key).detail = detail;
        const summaryState = controllerStates.get(key);
        const detailState = detail.dataset.health;
        controllerStates.set(key, data.unified ?
            (summaryState === 'problem' || detailState === 'problem' ? 'problem' :
             summaryState === 'ok' && detailState === 'ok' ? 'ok' : 'unknown') : detailState);
    }
    for (const [key, group] of groups) {
        group.originOnly = originOnlyControllers.has(key.replace(/\.galaxia\.local$/, ''));
    }
    for (const button of document.querySelectorAll('[data-state]')) {
        const selected = button.dataset.state;
        button.querySelector('strong').textContent = selected ?
            Array.from(groups.keys()).filter(key => (controllerStates.get(key) || 'unknown') === selected).length +
            (selected === 'problem' ? data.errors.length : 0) : groups.size;
    }
    function formatDates(container) {
        const formatter = new Intl.DateTimeFormat('pt-BR', {
            dateStyle: 'short', timeStyle: 'medium', timeZone: 'America/Sao_Paulo',
        });
        for (const time of container.querySelectorAll('[data-replication-date]')) {
            const parsed = new Date(time.dateTime);
            if (Number.isFinite(parsed.getTime())) time.textContent = formatter.format(parsed);
        }
    }
    function openLog(title, template) {
        document.getElementById('replication-log-title').textContent = title;
        const body = document.getElementById('replication-log-body');
        body.replaceChildren();
        if (template) body.append(template.content.cloneNode(true));
        else body.textContent = 'Nenhuma saída de diagnóstico disponível para esta coleta.';
        document.getElementById('replication-log-dialog').showModal();
    }
    document.getElementById('replication-log-close').addEventListener('click', () => {
        document.getElementById('replication-log-dialog').close();
    });
    function render() {
        const query = search.value.trim().toLocaleLowerCase();
        const rows = Array.from(groups.values()).filter(group =>
            (!section.value || (group.originOnly ? section.value === 'Origem' :
                group.rows.some(row => row.section === section.value) ||
                (!group.rows.length && group.detail?.dataset.section === section.value))) &&
            (!state.value || (controllerStates.get(group.name.toLowerCase()) || 'unknown') === state.value) &&
            (!query || (group.name + ' ' + group.rows.map(row => row.detail).join(' ') + ' ' +
                (group.detail?.dataset.search || '')).toLocaleLowerCase().includes(query)));
        const body = document.getElementById('replication-rows');
        body.replaceChildren();
        for (const group of rows) {
            const tr = document.createElement('tr');
            const key = group.name.toLowerCase();
            const groupState = controllerStates.get(key) || 'unknown';
            const shownSection = group.originOnly ? 'Origem' : section.value;
            const visible = group.rows.filter(item => !shownSection || item.section === shownSection);
            const values = [
                displayHost(group.name),
                group.originOnly ? 'Origem' : visible.map(item => item.section).join(' / ') || group.detail?.dataset.section || 'Sem resumo',
                labels[groupState],
                visible.map(item => item.section + ': ' + (item.delta || '—')).join(' · ') || '—',
                visible.map(item => item.section + ': ' + (item.failures ?? '-') + ' / ' + (item.total ?? '-')).join(' · ') || '—',
                group.detail?.dataset.connectivity || 'Sem resultado',
                group.detail?.dataset.advertising || 'Sem resultado',
                visible.map(item => item.detail).filter(Boolean).join(' · ') || '—',
            ];
            for (const value of values) {
                const td = document.createElement('td');
                td.textContent = value;
                tr.append(td);
            }
            tr.children[0].title = group.name;
            let resultReason = group.detail?.dataset.resultReason || labels[groupState];
            if (data.unified && groupState === 'problem' && group.detail?.dataset.health !== 'problem') resultReason = 'Falha ou alerta informado no resumo de replicação';
            if (data.unified && groupState === 'unknown' && group.detail?.dataset.health === 'ok') resultReason = 'Resumo incompleto ou indisponível nesta coleta';
            tr.children[2].replaceChildren(statusIcon(groupState === 'ok', resultReason));
            for (const index of [5, 6]) {
                tr.children[index].replaceChildren(statusIcon(values[index] === 'Aprovado', values[index]));
            }
            body.append(tr);
            const panelRow = document.createElement('tr');
            panelRow.className = 'replication-expanded';
            const panel = document.createElement('td');
            panel.colSpan = 9;
            panelRow.append(panel);
            panelRow.hidden = !expanded.has(key);
            panelRow.id = 'replication-dc-' + key;
            if (group.detail) panel.append(group.detail.content.cloneNode(true));
            else panel.textContent = 'Aguardando coleta detalhada deste controlador no Rigel.';
            formatDates(panel);
            const toggle = document.createElement('button');
            toggle.type = 'button';
            toggle.className = 'replication-expand';
            toggle.setAttribute('aria-label', 'Detalhes de ' + displayHost(group.name));
            toggle.setAttribute('aria-controls', panelRow.id);
            toggle.setAttribute('aria-expanded', String(!panelRow.hidden));
            toggle.addEventListener('click', () => {
                panelRow.hidden = !panelRow.hidden;
                toggle.setAttribute('aria-expanded', String(!panelRow.hidden));
                if (panelRow.hidden) expanded.delete(key);
                else expanded.add(key);
            });
            const actions = document.createElement('td');
            actions.className = 'replication-actions';
            const log = document.createElement('button');
            log.type = 'button';
            log.className = 'replication-log-button';
            const logIcon = document.createElement('i');
            logIcon.className = 'bi bi-file-earmark-text';
            logIcon.setAttribute('aria-hidden', 'true');
            log.append(logIcon);
            log.title = 'Ver log de ' + displayHost(group.name);
            log.setAttribute('aria-label', 'Log de ' + displayHost(group.name));
            log.addEventListener('click', () => openLog('Log · ' + displayHost(group.name),
                group.detail?.content.querySelector('.replication-log-content')));
            actions.append(log, toggle);
            tr.append(actions);
            body.append(panelRow);
        }
        document.getElementById('replication-count').textContent = `${rows.length} de ${groups.size} controladores`;
        document.getElementById('replication-empty').hidden = rows.length > 0;
        document.querySelectorAll('[data-state]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.state === state.value)));
    }
    [search, section, state].forEach(control => control.addEventListener('input', render));
    document.querySelectorAll('[data-state]').forEach(button => button.addEventListener('click', () => { state.value = button.dataset.state; render(); }));
    const aware = /(?:Z|[+-]\d{2}:\d{2})$/i.test(data.timestamp);
    const parsed = aware ? new Date(data.timestamp) : null;
    const time = document.getElementById('replication-time');
    time.title = data.timestamp;
    if (parsed && Number.isFinite(parsed.getTime())) {
        time.textContent = new Intl.DateTimeFormat('pt-BR', {
            dateStyle: 'short', timeStyle: 'medium', timeZone: 'America/Sao_Paulo',
        }).format(parsed);
        document.getElementById('replication-timezone').textContent = '(Brasília)';
        const showAge = () => {
            const age = Math.floor((Date.now() - parsed.getTime()) / 60000);
            document.getElementById('replication-age').textContent = age < 0 ? 'Horário da coleta no futuro' : `Coleta há ${age} min`;
        };
        showAge();
        window.setInterval(showAge, 60000);
    } else if (data.timestamp) {
        // Format wall-clock components directly: an unspecified zone is not the browser's zone.
        const parts = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?$/.exec(data.timestamp);
        const values = parts ? parts.slice(1).map(Number) : [];
        const check = parts ? new Date(Date.UTC(values[0], values[1] - 1, ...values.slice(2))) : null;
        const valid = check && [check.getUTCFullYear(), check.getUTCMonth() + 1, check.getUTCDate(),
            check.getUTCHours(), check.getUTCMinutes(), check.getUTCSeconds()].every((value, index) => value === values[index]);
        if (valid) {
            time.textContent = `${parts[3]}/${parts[2]}/${parts[1]} às ${parts[4]}:${parts[5]}:${parts[6]}`;
            document.getElementById('replication-timezone').textContent = '(fuso não informado)';
        } else {
            time.textContent = 'Data não reconhecida';
        }
    }
    document.getElementById('replication-refresh').addEventListener('submit', event => {
        const button = event.currentTarget.querySelector('button');
        if (button.disabled) { event.preventDefault(); return; }
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.querySelector('i').className = 'replication-spinner';
        button.querySelector('span').textContent = ' Consultando...';
    });
    window.addEventListener('pageshow', () => {
        const button = document.querySelector('#replication-refresh button');
        button.disabled = false;
        button.removeAttribute('aria-busy');
        button.querySelector('i').className = 'bi bi-arrow-clockwise';
        button.querySelector('span').textContent = ' Atualizar coleta';
    });
    const domainDetails = document.getElementById('replication-domain-details');
    if (domainDetails) {
        const card = document.getElementById('replication-domain-card');
        card.hidden = false;
        card.append(domainDetails.content.cloneNode(true));
    }
    for (const link of document.querySelectorAll('[data-replication-role]')) {
        link.addEventListener('click', () => {
            search.value = '';
            section.value = '';
            state.value = '';
            expanded.add(link.hash.slice('#replication-dc-'.length));
            render();
        });
    }
    const detailDate = new Intl.DateTimeFormat('pt-BR', {
        dateStyle: 'short', timeStyle: 'medium', timeZone: 'America/Sao_Paulo',
    });
    for (const time of document.querySelectorAll('[data-replication-date]')) {
        const parsed = new Date(time.dateTime);
        if (Number.isFinite(parsed.getTime())) time.textContent = detailDate.format(parsed);
    }
    render();
    const page = document.querySelector('.replication-page');
    const requested = new URL(location.href).searchParams.has('coleta');
    if (page.dataset.statusUrl && (requested || page.dataset.collecting === 'true')) {
        const progress = document.getElementById('replication-progress');
        progress.hidden = false;
        let failures = 0;
        async function pollCollection() {
            try {
                const response = await fetch(page.dataset.statusUrl, {credentials: 'same-origin', cache: 'no-store'});
                if (!response.ok) throw new Error('status unavailable');
                const status = await response.json();
                failures = 0;
                if (!status.active) {
                    const url = new URL(location.href);
                    url.searchParams.delete('coleta');
                    location.replace(url.href);
                    return;
                }
            } catch (_) {
                failures += 1;
                if (failures >= 3) {
                    progress.textContent = 'Não foi possível acompanhar a coleta. Recarregue a página para conferir o resultado.';
                    return;
                }
            }
            window.setTimeout(pollCollection, 5000);
        }
        window.setTimeout(pollCollection, 1000);
    }
})();
