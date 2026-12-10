(() => {
    'use strict';
    const root = document.getElementById('server-inventory');
    if (!root) return;
    const el = id => document.getElementById(id);
    const node = (tag, text, className) => {
        const item = document.createElement(tag);
        if (text !== undefined) item.textContent = String(text);
        if (className) item.className = className;
        return item;
    };
    const key = row => JSON.stringify([row.regional, String(row.id), row.ip]);
    const address = row => `/api/regional/${encodeURIComponent(row.regional)}/servidor/${encodeURIComponent(row.id)}`;
    const labels = {online: 'Online', offline: 'Offline', maintenance: 'Manuten\u00e7\u00e3o', inativo: 'Inativo', unknown: 'Indefinido', warning: 'Aten\u00e7\u00e3o'};
    const known = ['online', 'offline', 'maintenance', 'inativo'];
    const matchesState = (row, state) => !state || (state === 'other' ? !known.includes(row.status)
        : state === 'paused' ? ['maintenance', 'inativo'].includes(row.status) : row.status === state);
    const value = input => input === null || input === undefined || input === '' ? 'N\u00e3o informado' : String(input);
    function date(input) {
        if (!input) return 'Sem verifica\u00e7\u00e3o';
        if (!/(Z|[+-]\d\d:\d\d)$/i.test(String(input))) return `${String(input).replace('T', ' ')} (sem fuso)`;
        const parsed = new Date(input);
        return Number.isNaN(parsed.getTime()) ? 'Data indispon\u00edvel' : parsed.toLocaleString('pt-BR');
    }
    let rows = JSON.parse(el('server-inventory-data').textContent);
    let selected = null;
    let reading = false;
    let testing = false;
    const hardware = new Map();
    const pending = new Set();

    function selectedRow() { return rows.find(row => key(row) === selected); }
    function regionalOptions() {
        const select = el('inventory-regional');
        const previous = select.value;
        select.replaceChildren(new Option('Todas as regionais', ''));
        const options = new Map(rows.map(row => [row.regional, row.regional_nome]));
        [...options].sort((a, b) => a[1].localeCompare(b[1])).forEach(([code, name]) => select.add(new Option(name, code)));
        if (options.has(previous)) select.value = previous;
    }
    function renderRows() {
        const query = el('searchInput').value.trim().normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
        const regional = el('inventory-regional').value;
        const state = el('inventory-status').value;
        root.querySelectorAll('[data-status-filter]').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.statusFilter === state));
        });
        const filtered = rows.filter(row => {
            const text = [row.nome, row.ip, row.regional, row.regional_nome, row.sistema_operacional, row.funcao, row.modelo].join(' ').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
            return (!query || text.includes(query)) && (!regional || row.regional === regional)
                && matchesState(row, state);
        });
        el('servers-total').textContent = rows.length;
        el('servers-online').textContent = rows.filter(row => row.status === 'online').length;
        el('servers-offline').textContent = rows.filter(row => row.status === 'offline').length;
        el('servers-paused').textContent = rows.filter(row => ['maintenance', 'inativo'].includes(row.status)).length;
        el('servers-other').textContent = rows.filter(row => !known.includes(row.status)).length;
        el('inventory-count').textContent = `${filtered.length} de ${rows.length} servidores`;
        el('inventory-empty').hidden = filtered.length !== 0;
        const fragment = document.createDocumentFragment();
        for (const row of filtered) {
            const tr = node('tr');
            if (key(row) === selected) tr.className = 'is-selected';
            const name = node('button', value(row.nome), 'server-name');
            name.type = 'button';
            name.addEventListener('click', () => open(row, false));
            const first = node('td'); first.append(name, node('small', value(row.ip)));
            first.append(node('small', row.regional_nome, 'server-mobile-regional'));
            const regionalCell = node('td', row.regional_nome); regionalCell.append(node('small', row.regional));
            const stateCell = node('td');
            stateCell.append(node('span', labels[row.status] || 'Indefinido', `inventory-state ${known.includes(row.status) ? row.status : 'unknown'}`));
            if (row.coleta_status_confirmada === false) stateCell.append(node('small', 'Coleta inconclusiva'));
            else if (row.conectividade_desatualizada) stateCell.append(node('small', 'Dado antigo'));
            stateCell.append(node('small', date(row.ultima_verificacao), 'server-mobile-time'));
            const actions = node('td');
            const button = node('button', undefined, 'btn btn-outline-info server-open');
            button.type = 'button'; button.title = 'Consultar hardware'; button.setAttribute('aria-label', `Consultar hardware de ${value(row.nome)}`);
            button.disabled = row.id === null || row.id === undefined || row.id === '';
            button.append(node('i', undefined, 'bi bi-cpu'));
            button.addEventListener('click', () => open(row, true));
            actions.append(button);
            tr.append(first, regionalCell, node('td', value(row.sistema_operacional)), stateCell, node('td', date(row.ultima_verificacao)), actions);
            fragment.append(tr);
        }
        el('inventory-rows').replaceChildren(fragment);
    }
    function open(row, load) {
        selected = key(row);
        renderRows(); renderDetails();
        if (load && !hardware.has(selected)) loadHardware();
        if (window.innerWidth <= 1200) el('server-details').scrollIntoView({behavior: 'smooth', block: 'start'});
    }
    function renderDetails() {
        const row = selectedRow();
        el('details-empty').hidden = Boolean(row);
        el('details-selected').hidden = !row;
        if (!row) return;
        el('details-name').textContent = value(row.nome);
        el('details-address').textContent = `${value(row.ip)} / ${row.regional_nome}`;
        el('details-regional').href = `/regional/${encodeURIComponent(row.regional)}`;
        el('server-test').disabled = testing || !row.ip || !row.id;
        const loading = pending.has(selected);
        el('hardware-load').disabled = loading || !row.id;
        el('hardware-load').setAttribute('aria-busy', String(loading));
        const indicator = node(loading ? 'span' : 'i', undefined, loading ? 'inventory-spinner' : 'bi bi-cpu');
        indicator.setAttribute('aria-hidden', 'true');
        el('hardware-load').replaceChildren(indicator, document.createTextNode(loading ? 'Consultando...' : 'Consultar hardware'));
        const saved = hardware.get(selected);
        const hw = saved?.data || {};
        el('details-status').textContent = loading ? 'Consulta de hardware em andamento.' : saved?.error ? (saved.data ? 'Falha na consulta de hardware. Dados anteriores preservados.' : 'Falha na consulta de hardware. Tente novamente.') : saved ? 'Hardware recebido.' : 'Hardware ainda n\u00e3o consultado.';
        const facts = [
            ['Modelo', hw.modelo || row.modelo], ['Fabricante', hw.fabricante],
            ['Sistema', hw.sistema_operacional || row.sistema_operacional], ['Fun\u00e7\u00e3o', row.funcao],
            ['Mem\u00f3ria', hw.memoria_gib !== null && hw.memoria_gib !== undefined ? `${hw.memoria_gib} GiB` : null],
            ['CPU', hw.cpu?.model], ['Processadores', hw.cpu?.count], ['Uptime', hw.uptime],
        ];
        el('hardware-facts').replaceChildren(...facts.map(([label, content]) => {
            const block = node('div'); block.append(node('dt', label), node('dd', value(content))); return block;
        }));
        const disks = Array.isArray(hw.discos) ? hw.discos : [];
        el('hardware-disks').replaceChildren(...disks.map(disk => {
            const block = node('div', undefined, 'hardware-disk');
            block.append(node('strong', `${value(disk.drive)}${disk.volumeName ? ` / ${disk.volumeName}` : ''}`));
            block.append(node('span', `${value(disk.freeGB)} GB livres / ${value(disk.totalGB)} GB`));
            if (typeof disk.totalGB === 'number' && disk.totalGB > 0 && typeof disk.freeGB === 'number' && disk.freeGB >= 0 && disk.freeGB <= disk.totalGB) {
                const progress = node('progress'); progress.max = 100; progress.value = (1 - disk.freeGB / disk.totalGB) * 100;
                progress.setAttribute('aria-label', `Espa\u00e7o utilizado: ${progress.value.toFixed(1)}%`); block.append(progress);
            }
            return block;
        }));
        if (!disks.length) el('hardware-disks').append(node('p', 'Discos n\u00e3o informados.'));
        const protection = hw.bitdefender;
        el('hardware-protection').replaceChildren(node('p', !protection ? 'Prote\u00e7\u00e3o n\u00e3o informada.' : protection.installed === true ? 'Bitdefender identificado' : 'Bitdefender n\u00e3o identificado na resposta'));
        if (Array.isArray(protection?.services)) {
            for (const service of protection.services.slice(0, 10)) {
                el('hardware-protection').append(node('p', `${value(service.DisplayName || service.displayName || service.Name || service.name)} / ${value(service.Status || service.status)}`));
            }
        }
        el('hardware-received').textContent = saved?.received ? `Recebido em ${date(saved.received)}` : '';
    }
    async function loadHardware() {
        const row = selectedRow();
        if (!row || pending.has(selected)) return;
        const target = selected;
        pending.add(target); renderDetails();
        try {
            const response = await fetch(`${address(row)}/hardware`, {cache: 'no-store'});
            const result = await response.json();
            if (!response.ok || !result.success || !result.hardware || typeof result.hardware !== 'object') throw new Error('hardware');
            hardware.set(target, {data: result.hardware, received: new Date().toISOString()});
        } catch (_) {
            hardware.set(target, {...hardware.get(target), error: true});
        } finally {
            pending.delete(target);
            if (selected === target) renderDetails();
        }
    }
    async function reload() {
        if (reading) return;
        reading = true; el('inventory-reload').disabled = true;
        try {
            const response = await fetch(root.dataset.feed, {cache: 'no-store'});
            const result = await response.json();
            if (!response.ok || !result.success || !Array.isArray(result.servidores)) throw new Error('inventory');
            rows = result.servidores;
            if (!selectedRow()) selected = null;
            regionalOptions(); renderRows(); renderDetails();
            el('inventory-error').hidden = true;
            el('inventory-updated').textContent = `Leitura: ${new Date().toLocaleTimeString('pt-BR')}`;
        } catch (_) {
            el('inventory-error').textContent = 'Falha ao atualizar o invent\u00e1rio. \u00daltima leitura preservada.';
            el('inventory-error').hidden = false;
        } finally {
            reading = false; el('inventory-reload').disabled = false;
        }
    }
    el('server-test').addEventListener('click', async () => {
        const row = selectedRow(); if (!row || testing) return;
        testing = true; renderDetails();
        try {
            const response = await fetch(`${address(row)}/testar`, {method: 'POST'});
            const result = await response.json();
            if (!response.ok || !result.success) throw new Error('test');
            await reload();
        } catch (_) {
            el('details-status').textContent = 'Falha ao verificar conectividade.';
        } finally { testing = false; el('server-test').disabled = !selectedRow(); }
    });
    el('details-close').addEventListener('click', () => { selected = null; renderRows(); renderDetails(); });
    el('hardware-load').addEventListener('click', loadHardware);
    el('inventory-reload').addEventListener('click', reload);
    el('searchInput').addEventListener('input', renderRows);
    el('inventory-regional').addEventListener('change', renderRows);
    el('inventory-status').addEventListener('change', renderRows);
    root.querySelectorAll('[data-status-filter]').forEach(button => {
        button.addEventListener('click', () => {
            el('inventory-status').value = button.dataset.statusFilter;
            renderRows();
        });
    });
    regionalOptions(); renderRows();
    setInterval(() => { if (!document.hidden) reload(); }, 30000);
})();
