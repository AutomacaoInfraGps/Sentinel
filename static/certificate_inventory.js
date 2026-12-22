(() => {
    const page = document.getElementById('certificatePage');
    if (!page) return;

    const refresh = page.querySelector('[data-certificate-refresh]');
    const inventory = page.querySelector('[data-certificate-inventory]');
    const feedback = page.querySelector('[data-certificate-feedback]');
    const logs = page.querySelector('[data-certificate-logs]');
    const logStatus = logs.querySelector('[data-certificate-log-status]');
    const logList = logs.querySelector('[data-certificate-log-list]');
    const refreshLabel = refresh.querySelector('span');
    const defaultRefreshLabel = refreshLabel.textContent;
    const filters = { search: '', status: 'all', order: 'asc' };
    const normalize = (text) => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();

    let logRequest = 0;
    async function loadLogs() {
        const request = ++logRequest;
        logStatus.textContent = 'Carregando histórico…';
        try {
            const response = await fetch(logs.dataset.certificateLogs, { headers: { Accept: 'application/json' } });
            const payload = await response.json();
            if (!response.ok || !Array.isArray(payload.events)) {
                throw new Error('Não foi possível carregar o histórico da coleta.');
            }
            if (request !== logRequest) return;
            const entries = payload.events.map((event) => {
                const item = document.createElement('li');
                item.dataset.result = event.status;
                const title = document.createElement('strong');
                title.textContent = event.title;
                const time = document.createElement('time');
                time.dateTime = event.timestamp;
                time.textContent = event.time;
                const description = document.createElement('p');
                description.textContent = event.description;
                item.append(title, time, description);
                return item;
            });
            logList.replaceChildren(...entries);
            logList.hidden = entries.length === 0;
            logStatus.textContent = entries.length ? '' : 'Nenhum evento de coleta registrado.';
        } catch {
            if (request !== logRequest) return;
            logStatus.textContent = 'Não foi possível carregar o histórico da coleta.';
        }
    }
    logs.addEventListener('toggle', () => {
        if (logs.open) loadLogs();
    });

    function mountFilters() {
        const toolbar = inventory.querySelector('[data-certificate-toolbar]');
        if (!toolbar) return;

        const search = toolbar.querySelector('[data-certificate-search]');
        const status = toolbar.querySelector('[data-certificate-status]');
        const order = toolbar.querySelector('[data-certificate-order]');
        const list = inventory.querySelector('[data-certificate-list]');
        const empty = inventory.querySelector('[data-certificate-no-matches]');
        const count = inventory.querySelector('[data-certificate-count]');
        const rows = Array.from(list.children);

        function filterRows() {
            const query = normalize(filters.search);
            let visible = 0;
            for (const row of rows) {
                const statusMatches = filters.status === 'all' || row.dataset.status === filters.status;
                row.hidden = !statusMatches || !normalize(row.dataset.search).includes(query);
                if (!row.hidden) visible++;
            }
            count.textContent = `Exibindo ${visible} de ${rows.length}`;
            empty.hidden = visible > 0;
        }

        function sortRows() {
            const direction = filters.order === 'desc' ? -1 : 1;
            const sorted = rows.slice().sort((left, right) => {
                const a = left.dataset.expiration;
                const b = right.dataset.expiration;
                if (!a || !b) return Number(!a) - Number(!b);
                return a.localeCompare(b) * direction;
            });
            list.append(...sorted);
        }

        search.value = filters.search;
        status.value = filters.status;
        order.value = filters.order;
        search.addEventListener('input', () => {
            filters.search = search.value;
            filterRows();
        });
        status.addEventListener('change', () => {
            filters.status = status.value;
            filterRows();
        });
        order.addEventListener('change', () => {
            filters.order = order.value;
            sortRows();
        });
        empty.querySelector('[data-certificate-reset]').addEventListener('click', () => {
            filters.search = search.value = '';
            filters.status = status.value = 'all';
            filterRows();
            search.focus();
        });

        if (filters.order === 'desc') sortRows();
        filterRows();
        toolbar.hidden = false;
    }

    refresh.addEventListener('click', async () => {
        refresh.disabled = true;
        inventory.setAttribute('aria-busy', 'true');
        refreshLabel.textContent = 'Atualizando…';
        feedback.dataset.state = 'pending';
        feedback.textContent = 'Consultando a origem dos certificados…';

        try {
            const response = await fetch(refresh.dataset.certificateRefresh, {
                method: 'POST',
                headers: { Accept: 'application/json' },
            });
            const payload = await response.json();
            if (!response.ok || payload.status !== 'success' || typeof payload.html !== 'string') {
                throw new Error(payload.message || 'A atualização não pôde ser concluída.');
            }
            inventory.innerHTML = payload.html;
            mountFilters();
            feedback.dataset.state = 'success';
            feedback.textContent = 'Coleta concluída. O relatório foi atualizado.';
        } catch (error) {
            feedback.dataset.state = 'error';
            feedback.textContent = error instanceof SyntaxError
                ? 'A atualização não pôde ser concluída. Verifique sua sessão.'
                : error.message || 'A atualização não pôde ser concluída.';
        } finally {
            refresh.disabled = false;
            refreshLabel.textContent = defaultRefreshLabel;
            inventory.removeAttribute('aria-busy');
            if (logs.open) loadLogs();
        }
    });

    refresh.hidden = false;
    logs.hidden = false;
    mountFilters();
})();
