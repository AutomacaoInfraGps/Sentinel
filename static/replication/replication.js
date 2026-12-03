(() => {
    'use strict';
    const data = JSON.parse(document.getElementById('replication-data').textContent);
    const search = document.getElementById('replication-search');
    const section = document.getElementById('replication-section');
    const state = document.getElementById('replication-state');
    const labels = {ok: 'Sem falhas', problem: 'Falhas / alerta', unknown: 'Inconclusivo'};
    const icons = {ok: 'bi-check-circle text-success', problem: 'bi-exclamation-triangle text-danger', unknown: 'bi-question-circle text-secondary'};
    // Classify each full controller across both sections, matching the counters.
    const controllerStates = new Map();
    for (const row of data.rows) {
        const key = row.name.toLowerCase();
        const previous = controllerStates.get(key);
        if (!previous || row.state === 'problem' || (previous === 'ok' && row.state === 'unknown')) controllerStates.set(key, row.state);
    }
    function render() {
        const query = search.value.trim().toLocaleLowerCase();
        const rows = data.rows.filter(row => (!section.value || row.section === section.value) &&
            (!state.value || (row.name && controllerStates.get(row.name.toLowerCase()) === state.value)) &&
            (!query || (row.name + ' ' + row.detail).toLocaleLowerCase().includes(query)));
        const body = document.getElementById('replication-rows');
        body.replaceChildren();
        for (const row of rows) {
            const tr = document.createElement('tr');
            for (const value of [row.name || 'Não informado', row.section, labels[row.state], row.delta || 'Não informado',
                `${row.failures ?? '-'} / ${row.total ?? '-'}`, row.detail || '-']) {
                const td = document.createElement('td');
                td.textContent = value;
                tr.append(td);
            }
            const result = document.createElement('span');
            result.className = 'replication-result';
            result.textContent = labels[row.state];
            const icon = document.createElement('i');
            icon.className = 'bi ' + icons[row.state];
            icon.setAttribute('aria-hidden', 'true');
            result.prepend(icon);
            tr.children[2].replaceChildren(result);
            body.append(tr);
        }
        document.getElementById('replication-count').textContent = `${rows.length} de ${data.rows.length} registros de origem / destino`;
        document.getElementById('replication-empty').hidden = rows.length > 0;
        document.querySelectorAll('[data-state]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.state === state.value)));
    }
    [search, section, state].forEach(control => control.addEventListener('input', render));
    document.querySelectorAll('[data-state]').forEach(button => button.addEventListener('click', () => { state.value = button.dataset.state; render(); }));
    const aware = /(?:Z|[+-]\d{2}:\d{2})$/i.test(data.timestamp);
    const parsed = aware ? new Date(data.timestamp) : null;
    if (parsed && Number.isFinite(parsed.getTime())) {
        document.getElementById('replication-time').textContent = parsed.toLocaleString('pt-BR');
        const showAge = () => {
            const age = Math.floor((Date.now() - parsed.getTime()) / 60000);
            document.getElementById('replication-age').textContent = age < 0 ? 'Horário da coleta no futuro' : `Coleta há ${age} min`;
        };
        showAge();
        window.setInterval(showAge, 60000);
    } else if (data.timestamp) {
        document.getElementById('replication-time').textContent = data.timestamp + ' (sem fuso ou formato não reconhecido)';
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
        button.querySelector('span').textContent = ' Atualizar dados';
    });
    render();
})();
