import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { runInNewContext } from 'node:vm';

// Executes the actual widget, with only DOM and HTTP boundaries replaced.
export async function run({ deferred = false } = {}) {
    const names = ['document', 'window', 'fetch'];
    const previous = names.map((name) => Object.getOwnPropertyDescriptor(globalThis, name));
    class Element {
        children = [];
        listeners = {};
        dataset = {};
        hidden = false;
        textContent = '';
        addEventListener(name, callback) { this.listeners[name] = callback; }
        setAttribute() {}
        replaceChildren() { this.children = []; }
        append(...items) { this.children.push(...items); }
        appendChild(item) { this.children.push(item); }
    }
    const ids = ['notificationWidget', 'notificationLauncher', 'notificationPanel', 'notificationClose',
        'notificationClear', 'notificationCount', 'notificationSummary', 'notificationList',
        'notificationEmpty', 'notificationEmptyTitle', 'notificationEmptyText', 'notificationInitialState'];
    const elements = Object.fromEntries(ids.map((id) => [id, new Element()]));
    const initial = [...Array.from({ length: 501 }, (_, index) => ({ id: String(index), read: false })),
        { id: 'persistent', persistent: true, read: false }];
    elements.notificationInitialState.textContent = deferred ? 'null' : JSON.stringify({ success: true, notifications: initial, unread_count: 502 });
    elements.notificationWidget.dataset = { seenUrl: '/seen', clearUrl: '/clear', listUrl: '/list' };
    elements.notificationPanel.hidden = true;
    const document = { title: 'Sentinel', getElementById: (id) => elements[id],
        createElement: () => new Element(), addEventListener() {} };
    let status = 503;
    let success = false;
    let networkFailure = false;
    const requests = [];
    let releaseInitial;
    const initialResponse = new Promise((resolve) => { releaseInitial = resolve; });
    try {
        globalThis.document = document;
        globalThis.window = { setTimeout: () => 1, clearTimeout() {}, addEventListener() {} };
        globalThis.fetch = async (url, options = {}) => {
            requests.push({ url, ids: options.body ? JSON.parse(options.body).ids : [] });
            if (networkFailure) throw new Error('Unavailable');
            if (deferred && requests.length === 1 && url === '/list') return initialResponse;
            if (url === '/list') return { ok: true, json: async () => ({ notifications: [initial.at(-1)], unread_count: 1 }) };
            return { ok: status === 200, json: async () => ({ success }) };
        };
        const script = await readFile(new URL('../../static/notifications/notifications.js', import.meta.url), 'utf8');
        runInNewContext(script, { document, window: globalThis.window, fetch: globalThis.fetch,
                                 AbortController }, { filename: 'notifications.js' });
        if (deferred) {
            assert.equal(requests.length, 1);
            assert.equal(requests[0].url, '/list');
            assert.equal(document.title, 'Sentinel');
            assert.equal(elements.notificationList.children.length, 0);
            // Opening before the response must not submit an empty or guessed state.
            await elements.notificationLauncher.listeners.click();
            assert.equal(requests.length, 1);
            releaseInitial({ ok: true, json: async () => ({ success: true, notifications: initial, unread_count: 502 }) });
            await new Promise((resolve) => setImmediate(resolve));
            assert.equal(document.title, '(502) Sentinel');
        }
        const open = async () => {
            elements.notificationClose.listeners.click();
            await elements.notificationLauncher.listeners.click();
        };
        const unread = () => elements.notificationList.children.filter((item) => item.className.includes('is-unread')).length;
        await open();
        assert.equal(unread(), 502);
        assert.match(elements.notificationSummary.textContent, /Nao foi possivel salvar/);
        assert.equal(document.title, '(502) Sentinel');
        status = 200;
        await open(); // HTTP 200 is insufficient when success is false.
        assert.equal(unread(), 502);
        networkFailure = true;
        await open();
        assert.equal(unread(), 502);
        networkFailure = false;
        success = true;
        await open();
        assert.equal(requests.at(-1).ids.length, 500);
        assert.equal(unread(), 2); // One unsubmitted ID and the persistent alert.
        assert.equal(document.title, '(2) Sentinel');
        status = 503;
        await elements.notificationClear.listeners.click();
        assert.equal(unread(), 2);
        assert.equal(elements.notificationClear.disabled, false);
        assert.equal(requests.at(-1).ids.length, 500);
        status = 200;
        await elements.notificationClear.listeners.click();
        assert.equal(unread(), 1);
        assert.equal(document.title, '(1) Sentinel');
        return 'Widget real: 503, success:false e falha de rede sem falsa confirmacao; limite 500; persistentes preservados; limpeza e recuperacao verificadas.';
    } finally {
        names.forEach((name, index) => {
            if (previous[index]) Object.defineProperty(globalThis, name, previous[index]);
            else delete globalThis[name];
        });
    }
}
