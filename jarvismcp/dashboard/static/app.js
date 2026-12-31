/* The JarvisMCP dashboard. Server names, tool descriptions and results come from other
   programs, so everything is put on the page as text, never as HTML. */

'use strict';

const $ = (selector) => document.querySelector(selector);

function h(tag, props = {}, ...children) {
    const svg = ['svg', 'rect', 'text', 'title', 'path', 'circle', 'line', 'g'].includes(tag);
    const node = svg ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
        if (value === false || value === null || value === undefined) continue;
        if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value === true ? '' : value);
    }
    node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
    return node;
}

const data = { state: null, usage: null, job: null, connections: null, found: null };
const view = { search: '', server: '', level: '', sort: 'name', selected: new Set(), openCall: null, outcome: '', ask: true, silent: true, busy: new Set() };
const drawn = {};
let shownPage = null;
let message = '';

async function api(url, body) {
    const options = body === undefined ? { cache: 'no-store' }
        : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    const response = await fetch(url, options);
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || `The dashboard answered ${response.status}.`);
    return result;
}

/** Run a change, show why if it fails, then redraw. */
async function act(key, work) {
    if (view.busy.has(key)) return;
    view.busy.add(key);
    message = '';
    render(true);
    try {
        await work();
    } catch (error) {
        message = error.message;
    }
    view.busy.delete(key);
    await refresh(true);
}

const PAGES = ['overview', 'servers', 'connect', 'settings'];
const route = () => location.hash.slice(1).split('/');
const page = () => (PAGES.includes(route()[0]) ? route()[0] : 'overview');
/** On the Servers page, #servers/<name> is that server's own page. */
const subpage = () => (page() === 'servers' ? decodeURIComponent(route()[1] || '') : '');
const allTools = () => (data.state?.servers || []).flatMap((server) => server.tools.map((tool) => ({ ...tool, server: server.id, on: server.on })));
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

async function refresh(force = false) {
    try {
        const jobs = [
            api('/api/state').then((value) => { data.state = value; }),
            api('/api/mcp').then((value) => { data.job = value.job; }),
        ];
        if (page() === 'overview') jobs.push(api('/api/usage').then((value) => { data.usage = value; }));
        if (page() === 'servers' && data.found === null) jobs.push(api('/api/import').then((value) => { data.found = value.servers.filter((item) => !item.added); }));
        if (page() === 'connect') jobs.push(api(`/api/connect?ask=${view.ask ? 1 : 0}`).then((value) => { data.connections = value; }));
        await Promise.all(jobs);
    } catch (error) {
        message = `Can't reach the dashboard. Is it still running? (${error.message})`;
    }
    render(force);
}

/** Redraws the current page only when something changed, so typing and open lists survive. */
function render(force = false) {
    const name = page();
    document.querySelectorAll('nav a').forEach((link) => link.toggleAttribute('aria-current', link.hash === `#${name}`));
    document.querySelectorAll('main section').forEach((section) => { section.hidden = section.id !== name; });
    const problems = [message, ...(data.state?.errors || [])].filter(Boolean);
    $('#banner').hidden = !problems.length;
    $('#banner').textContent = problems.join('\n');
    if (!data.state) {
        if (!$(`#${name}`).childElementCount) show($(`#${name}`), h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' }));
        return;
    }
    const section = $(`#${name}`);
    const focused = section.contains(document.activeElement) && ['SELECT', 'INPUT'].includes(document.activeElement.tagName);
    const snapshot = JSON.stringify([data.state, data.job, name === 'overview' ? data.usage : null, name === 'connect' ? data.connections : null, name === 'servers' ? data.found : null, subpage()]);
    if (!force && (focused || drawn[name] === snapshot)) return;
    drawn[name] = snapshot;
    if (subpage()) drawServerPage(section, subpage());
    else ({ overview: drawOverview, servers: drawServers, connect: drawConnect, settings: drawSettings })[name](section);
    section.querySelectorAll('.card, .tile').forEach((node, index) => node.style.setProperty('--i', Math.min(index, 14)));
    section.querySelectorAll('[data-count]').forEach((node) => countUp(node));
    if (shownPage !== `${name}/${subpage()}`) {
        shownPage = `${name}/${subpage()}`;
        window.scrollTo(0, 0);
        section.classList.add('enter');
        setTimeout(() => section.classList.remove('enter'), 1400);
    }
}

// ---------------------------------------------------------------- look and feel

const ICONS = {
    overview: 'M4 19V9M10 19V5M16 19v-7M2 20h20',
    servers: 'M4 5h16v5H4zM4 14h16v5H4zM8 7.5h.01M8 16.5h.01',
    tools: 'M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.4 2.4-2.1-.6-.6-2.1z',
    connect: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
    settings: 'M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4',
    sun: 'M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z',
    moon: 'M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z',
    check: 'M5 12.5l4.5 4.5L19 7.5',
};
const icon = (name) => h('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' },
    h('path', { d: ICONS[name] }));
const motion = () => document.documentElement.dataset.motion !== 'off' && !matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Numbers count up to their value, once, when a page is drawn. */
function countUp(node) {
    const target = Number(node.dataset.count);
    const suffix = node.dataset.suffix || '';
    if (!motion() || !Number.isFinite(target)) { node.textContent = `${target}${suffix}`; return; }
    const start = performance.now();
    const step = (now) => {
        const done = Math.min(1, (now - start) / 700);
        node.textContent = `${Math.round(target * (1 - (1 - done) ** 3))}${suffix}`;
        if (done < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
}

function toast(text, tone = '') {
    const node = h('div', { class: `toast ${tone}`, role: 'status' }, text);
    $('#toasts').append(node);
    setTimeout(() => { node.classList.add('leave'); setTimeout(() => node.remove(), 400); }, 4200);
}

function setUpChrome() {
    document.querySelectorAll('nav a[data-icon]').forEach((link) => link.prepend(icon(link.dataset.icon)));
    const toggle = $('#theme-toggle');
    const draw = () => toggle.replaceChildren(icon(document.documentElement.dataset.theme === 'dark' ? 'sun' : 'moon'));
    toggle.addEventListener('click', () => {
        jmTheme.set('theme', document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
        draw();
        if (page() === 'settings') render(true);
    });
    draw();
}

/** replaceChildren would print a missing part as "null". */
const show = (section, ...parts) => section.replaceChildren(...parts.filter(Boolean));

const heading = (title, subtitle, ...actions) => h('div', { class: 'head' },
    h('div', {}, h('h1', {}, title), h('p', { class: 'mute' }, subtitle)), h('div', { class: 'actions' }, actions));

// ---------------------------------------------------------------- overview

const OUTCOMES = ['succeeded', 'rejected', 'failed', 'blocked'];
const APPROVALS = { auto: 'Read-only', allowed: 'Always allowed', approved: 'You approved', denied: 'Not allowed' };

function dailyChart(calls) {
    const days = [...Array(14)].map((_, index) => {
        const date = new Date();
        date.setDate(date.getDate() - 13 + index);
        return { key: date.toDateString(), label: date.getDate(), ok: 0, no: 0 };
    });
    for (const call of calls) {
        const day = days.find((item) => item.key === new Date(call.timestamp).toDateString());
        if (day) day[call.outcome === 'succeeded' ? 'ok' : 'no'] += 1;
    }
    const top = Math.max(1, ...days.map((day) => day.ok + day.no));
    const bars = days.flatMap((day, index) => {
        const x = index * 40 + 8;
        const ok = (day.ok / top) * 110;
        const no = (day.no / top) * 110;
        const tip = () => h('title', {}, `${day.key}: ${day.ok} succeeded, ${day.no} did not`);
        return [
            h('rect', { x, y: 130 - ok, width: 24, height: ok, rx: 3, class: 'ok-fill' }, tip()),
            h('rect', { x, y: 130 - ok - no - (no ? 2 : 0), width: 24, height: no, rx: 3, class: 'no-fill' }, tip()),
            h('text', { x: x + 12, y: 146, 'text-anchor': 'middle' }, day.label),
            day.ok + day.no ? h('text', { x: x + 12, y: 124 - ok - no, 'text-anchor': 'middle' }, day.ok + day.no) : null,
        ];
    });
    return h('div', { class: 'card' }, h('h2', {}, 'Calls per day, last 14 days'),
        h('div', { class: 'legend' },
            h('span', {}, h('i', { class: 'ok-fill' }), 'Succeeded'),
            h('span', {}, h('i', { class: 'no-fill' }), 'Rejected, failed or blocked')),
        h('svg', { class: 'chart', viewBox: '0 0 560 150', role: 'img', 'aria-label': 'Tool calls per day' }, bars));
}

function topTools(calls) {
    const counts = new Map();
    for (const call of calls) {
        const name = `${call.server || '?'} · ${call.tool}`;
        counts.set(name, (counts.get(name) || 0) + 1);
    }
    const rows = [...counts].sort((a, b) => b[1] - a[1]).slice(0, 7);
    return h('div', { class: 'card' }, h('h2', {}, 'Most used tools'),
        rows.length ? rows.map(([name, count]) => h('div', { class: 'top' },
            h('span', { title: name }, name),
            h('svg', { viewBox: '0 0 120 8', preserveAspectRatio: 'none' },
                h('rect', { x: 0, y: 0, width: (count / rows[0][1]) * 120, height: 8, rx: 3, class: 'ok-fill' })),
            h('span', {}, count))) : h('p', { class: 'mute' }, 'Nothing yet.'));
}

function quotaCard(quota) {
    const used = quota.used ?? 0;
    const limit = quota.quota_limit ?? 0;
    const edit = () => {
        const newLimit = window.prompt(`${quota.provider}: calls allowed per period`, limit);
        if (newLimit === null) return;
        const newUsed = window.prompt(`${quota.provider}: already used when counting started`, quota.baseline_used ?? 0);
        if (newUsed === null) return;
        const start = window.prompt(`${quota.provider}: period start (YYYY-MM-DD)`, quota.period_start ?? '');
        if (start === null) return;
        act('quota', () => api('/api/quota', { provider: quota.provider, limit: Number(newLimit), used: Number(newUsed), period_start: start }));
    };
    return h('div', { class: 'card' },
        h('div', { class: 'row' }, h('h3', {}, quota.provider), h('button', { onclick: edit }, 'Edit')),
        h('p', {}, limit ? `${used} of ${limit} used` : `${used} used`),
        limit ? h('meter', { min: 0, max: limit, value: used, high: limit * 0.8, 'aria-label': `${quota.provider} quota` }) : null,
        h('small', {}, quota.period_start ? `Since ${quota.period_start}` : ''));
}

function callRows(calls) {
    return calls.slice(0, 60).flatMap((call) => {
        const open = view.openCall === call.id;
        const toggle = () => { view.openCall = open ? null : call.id; render(true); };
        const tone = { succeeded: 'good', failed: 'bad' }[call.outcome] || 'warn';
        const row = h('tr', { class: 'call', tabindex: 0, onclick: toggle, onkeydown: (event) => { if (event.key === 'Enter') toggle(); } },
            h('td', {}, new Date(call.timestamp).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })),
            h('td', { class: 'name' }, `${call.server || '?'} · ${call.tool}`),
            h('td', {}, APPROVALS[call.approval] || ''),
            h('td', { class: tone }, call.outcome));
        if (!open) return [row];
        return [row, h('tr', {}, h('td', { colspan: 4 },
            h('small', {}, 'Arguments'), h('pre', {}, call.arguments || ''),
            h('small', {}, `Result${call.duration_ms != null ? `, ${call.duration_ms} ms` : ''}`), h('pre', {}, call.detail || '')))];
    });
}

function drawOverview(section) {
    if (!data.usage) return;
    const calls = data.usage.calls;
    const count = (outcome) => calls.filter((call) => call.outcome === outcome).length;
    const week = calls.filter((call) => Date.now() - new Date(call.timestamp) < 7 * 864e5);
    const ran = count('succeeded') + count('failed');
    const attention = data.state.servers.filter((server) => ['failed', 'invalid', 'needs_confirmation'].includes(server.status));
    const stat = (value, label, suffix = '') => h('div', { class: 'card stat' },
        h('b', typeof value === 'number' ? { 'data-count': value, 'data-suffix': suffix } : {}, `${value}${suffix}`), h('span', { class: 'mute' }, label));
    const shown = view.outcome ? calls.filter((call) => call.outcome === view.outcome) : calls;
    section.replaceChildren(
        heading('Overview', 'What your harnesses did through JarvisMCP.'),
        h('div', { class: 'stack' },
            h('div', { class: 'stats' },
                stat(week.length, 'calls in the last 7 days'),
                ran ? stat(Math.round((count('succeeded') / ran) * 100), 'of calls that ran succeeded', '%') : stat('–', 'of calls that ran succeeded'),
                stat(count('rejected') + count('blocked'), 'rejected or blocked'),
                stat(allTools().filter((tool) => tool.on).length, `tools from ${plural(data.state.servers.filter((s) => s.on).length, 'server')}`)),
            attention.length ? h('div', { class: 'card' }, h('h2', { class: 'warn' }, 'Needs attention'),
                attention.map((server) => h('p', {}, `${server.id}: ${(server.error || server.status).split('\n')[0]}`)),
                h('a', { href: '#servers' }, 'Open Servers')) : null,
            h('div', { class: 'two' }, dailyChart(calls), topTools(calls)),
            data.usage.quotas.length ? h('div', { class: 'stats' }, data.usage.quotas.map(quotaCard)) : null,
            h('div', { class: 'card' },
                h('h2', {}, 'Recent calls'),
                h('div', { class: 'bar' }, ['', ...OUTCOMES].map((outcome) => h('button', {
                    class: view.outcome === outcome ? 'primary' : null,
                    onclick: () => { view.outcome = outcome; render(true); },
                }, outcome ? `${outcome} ${count(outcome)}` : `all ${calls.length}`))),
                shown.length ? h('div', { class: 'scroll' }, h('table', {},
                    h('thead', {}, h('tr', {}, ['When', 'Tool', 'Approval', 'Outcome'].map((title) => h('th', {}, title)))),
                    h('tbody', {}, callRows(shown))))
                    : h('p', { class: 'mute' }, 'No calls here yet. Connect a harness and ask it to use a tool.'),
                h('p', {}, h('small', {}, 'Figures cover the latest 500 calls. A harness’s own model tokens are not visible to JarvisMCP.')))));
}

// ---------------------------------------------------------------- servers

const STATUS = {
    ready: ['Ready', 'good'], connected: ['Ready', 'good'], checking: ['Checking…', 'mute'], switched_off: ['Off', 'mute'],
    failed: ['Failed', 'bad'], invalid: ['Invalid settings', 'bad'], needs_confirmation: ['Needs confirmation', 'warn'],
};

const running = () => Boolean(data.job?.running);

function drawServers(section) {
    const job = data.job;
    const problem = job?.report?.find((step) => ['failed', 'cancelled'].includes(step.status));
    const change = (action, name) => act('job', () => api(`/api/mcp/${action}`, name ? { name } : {}));
    show(section,
        heading('Servers', 'Every server here reaches all connected harnesses automatically.',
            h('button', { onclick: () => change('sync'), disabled: running(), title: 'Read every server again and confirm edited ones' }, 'Sync'),
            h('button', { class: 'primary', onclick: () => openAdd(), disabled: running() }, '+ Add a tool')),
        job ? h('p', { class: problem || job.error ? 'warn' : 'mute' }, running()
            ? `Working on ${job.action}… If a Windows window asks you to confirm, answer it.`
            : job.error || (problem ? `${problem.name}: ${problem.status} ${problem.error || ''}` : `Last ${job.action} finished.`)) : null,
        suggestion(),
        data.state.servers.length ? null : welcome(),
        h('div', { class: 'grid' }, data.state.servers.map((server) => {
            const [label, tone] = server.shared ? (STATUS[server.status] || [server.status, 'mute']) : ['Not shared', 'warn'];
            const open = () => { location.hash = `servers/${encodeURIComponent(server.id)}`; };
            return h('div', {
                class: 'card clickable', 'data-server': server.id, tabindex: 0, role: 'link', 'aria-label': `${server.id}: open its tools`,
                onclick: (event) => { if (!event.target.closest('button, a, input, label, pre, svg')) open(); },
                onkeydown: (event) => { if (event.key === 'Enter' && event.target === event.currentTarget) open(); },
            },
                h('div', { class: 'row' }, h('h3', {}, server.id),
                    h('button', {
                        class: 'switch', role: 'switch', 'aria-checked': String(server.on), 'aria-label': `${server.id} for harnesses`,
                        onclick: () => act(`switch-${server.id}`, () => api('/api/switch', { server: server.id, on: !server.on })),
                    })),
                h('p', {}, h('span', { class: `badge ${tone}` }, label), ' ', h('small', {}, server.builtin ? 'Built in' : 'Added by you')),
                h('p', { class: 'mute' }, server.on && server.tools.length ? `${plural(server.tools.length, 'tool')} · click to see them` : ''),
                server.warning ? h('p', { class: 'warn' }, server.warning) : null,
                server.error ? h('pre', {}, server.error) : null,
                bridgePanel(server.id),
                h('div', { class: 'actions' },
                    h('button', { onclick: open }, server.tools.length ? `Tools (${server.tools.length})` : 'Details'),
                    server.on ? h('button', { onclick: () => change('restart', server.id), disabled: running() }, 'Restart') : null,
                    server.builtin ? null : h('button', { class: 'danger', onclick: () => change('remove', server.id), disabled: running() }, 'Remove')));
        })));
}

/** The QR code the bridge printed, drawn from its half-block characters. */
function qrCode(text) {
    const lines = text.split(/\r?\n/);
    const width = Math.max(...lines.map((line) => line.length));
    const height = lines.length * 2 - 1; // the last line's lower half is past the margin
    let dark = '';
    lines.forEach((line, row) => [...line.padEnd(width, '\u2588')].forEach((char, column) => {
        // A full block is two light squares, a space two dark ones.
        if (char !== '\u2588' && char !== '\u2580') dark += `M${column},${row * 2}h1v1h-1z`;
        if (char !== '\u2588' && char !== '\u2584') dark += `M${column},${row * 2 + 1}h1v1h-1z`;
    }));
    return h('svg', { class: 'qr', viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'WhatsApp QR code' },
        h('rect', { x: 0, y: 0, width, height, class: 'qr-light' }), h('path', { d: dark, class: 'qr-dark' }));
}

function suggestion() {
    const found = data.found || [];
    if (!found.length || localStorage.getItem('jm-found-hidden') === String(found.length)) return null;
    return h('div', { class: 'card suggest' },
        h('div', {}, h('b', {}, `${plural(found.length, 'tool')} already set up in your other apps`),
            h('p', { class: 'mute' }, 'Claude Code, Copilot and similar apps each keep their own list. Bring them in here to use them everywhere.')),
        h('div', { class: 'actions' },
            h('button', { class: 'primary', onclick: () => openImport() }, 'Review'),
            h('button', { class: 'ghost', onclick: () => { localStorage.setItem('jm-found-hidden', String(found.length)); render(true); } }, 'Not now')));
}

function welcome() {
    return h('div', { class: 'card welcome' },
        h('h2', {}, 'Add your first tool'),
        h('p', {}, 'Tools are what your AI apps can use: your files, the web, GitHub, your notes. Pick one from the list, paste one you found, or bring in the ones you already use.'),
        h('div', { class: 'actions' },
            h('button', { class: 'primary', onclick: () => openAdd('pick') }, 'Browse the list'),
            h('button', { onclick: () => openImport() }, 'Bring in tools from other apps'),
            h('button', { onclick: () => openAdd('paste') }, 'Paste a config')));
}

function bridgePanel(name) {
    const bridge = data.state.presets.find((item) => item.name === name)?.bridge;
    if (!bridge) return null;
    const send = (body) => act('bridge', () => api('/api/preset', { name, ...body }));
    const silent = h('input', { type: 'checkbox', onchange: (event) => { view.silent = event.target.checked; event.target.blur(); } });
    silent.checked = view.silent;
    const [label, tone] = {
        running: ['Bridge running', 'good'], scan: ['Scan to link', 'warn'],
        starting: ['Bridge starting…', 'mute'], stopped: ['Bridge stopped', 'warn'],
    }[bridge.state];
    return h('div', { class: 'bridge' },
        h('p', { class: tone }, label),
        bridge.qr ? [qrCode(bridge.qr), h('p', {}, h('small', {}, 'On your phone: WhatsApp, Linked devices, Link a device. If it will not scan, press Stop and start again.'))] : null,
        bridge.detail ? h('p', {}, h('small', {}, bridge.detail)) : null,
        bridge.state === 'stopped'
            ? h('div', { class: 'actions' }, h('button', { class: 'primary', onclick: () => send({ start: true, silent: view.silent }) }, 'Start bridge'),
                h('label', {}, silent, ' Run silently'))
            : bridge.can_stop ? h('div', { class: 'actions' }, h('button', { onclick: () => send({ stop: true }) }, 'Stop bridge')) : null);
}

// ---------------------------------------------------------------- adding tools

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Everything that can be set up from a form: the built-in apps first, then the list. */
function offered() {
    const apps = data.state.presets.filter((preset) => !preset.added)
        .map((preset) => ({ ...preset, kind: 'preset', id: preset.name, category: 'Apps' }));
    const list = data.state.gallery.filter((entry) => !entry.added).map((entry) => ({ ...entry, kind: 'gallery' }));
    return [...apps, ...list];
}

/** A plain sentence for the usual reasons a server doesn't start. The raw text is shown below it. */
function explain(error) {
    const rules = [
        [/401|403|unauthori|forbidden|invalid.*(key|token)/i, 'The server refused the key or token. Check that it is correct and has the access it needs.'],
        [/ECONNREFUSED|connection refused|connect call failed|all connection attempts failed/i, 'Nothing answered at that address. If it is an app, is it open and is its plugin or server switched on?'],
        [/ENOENT|not found|no such file|cannot find|not recognized/i, 'The program or file could not be found. It may not be installed, or a path is wrong.'],
        [/timed out|timeout/i, 'The server did not answer in time. The first start can be slow while it downloads, so try again.'],
        [/certificate|ssl/i, 'The secure connection was refused because of its certificate.'],
    ];
    return (rules.find(([pattern]) => pattern.test(error)) || [null, 'The server did not start.'])[1];
}

const SAFETY = () => h('p', {}, h('small', {}, `Add only tools you trust: they run on this computer as you. ${data.state.can_confirm
    ? 'Windows will ask you to confirm.'
    : 'Confirmation windows are Windows only, so this is declined on this system.'} Keys are saved unencrypted in the servers file.`));

/** The one dialog, filled by whichever flow opened it. */
function openDialog(title, ...parts) {
    const dialog = $('#add');
    dialog.replaceChildren(h('h2', {}, title), ...parts.filter(Boolean),
        h('div', { class: 'actions' }, h('button', { class: 'ghost', onclick: () => dialog.close() }, 'Close')));
    if (!dialog.open) dialog.showModal();
    return dialog;
}

function openAdd(tab = 'pick') {
    const body = h('div', { class: 'wizard' });
    const tabs = h('div', { class: 'tabs', role: 'tablist' });
    const TABS = { pick: ['Pick from the list', pickTab], paste: ['Paste a config', pasteTab] };
    const ctx = {
        select: (name) => {
            tabs.replaceChildren(...Object.entries(TABS).map(([key, [label]]) => h('button', {
                role: 'tab', 'aria-selected': String(key === name), class: key === name ? 'primary' : null, onclick: () => ctx.select(key),
            }, label)));
            TABS[name][1](body, ctx);
        },
        again: () => ctx.select('pick'),
    };
    openDialog('Add a tool', tabs, body, SAFETY());
    ctx.select(tab);
}

function pickTab(body, ctx) {
    const search = h('input', { type: 'search', placeholder: 'Search, for example github or web', 'aria-label': 'Search tools' });
    const list = h('div', {});
    const tile = (entry) => h('button', {
        class: 'tile', disabled: Boolean(entry.problem), onclick: () => entryForm(body, entry, ctx),
    }, h('b', {}, entry.title), h('span', { class: 'mute' }, entry.description),
    entry.problem ? h('small', { class: 'warn' }, entry.problem) : null);
    const draw = () => {
        const words = search.value.toLowerCase();
        const shown = offered().filter((entry) => `${entry.title} ${entry.description} ${entry.category}`.toLowerCase().includes(words));
        const groups = new Map();
        shown.forEach((entry) => groups.set(entry.category, [...(groups.get(entry.category) || []), entry]));
        list.replaceChildren(...(shown.length
            ? [...groups].map(([category, items]) => h('div', {}, h('h3', { class: 'cat' }, category), h('div', { class: 'tiles' }, items.map(tile))))
            : [h('p', { class: 'mute' }, offered().length
                ? 'Nothing matches. For any other server, use Paste a config.' : 'Everything in the list is already added.')]));
    };
    search.addEventListener('input', draw);
    show(body, search, list, h('p', { class: 'mute' }, 'Folders and Git repositories are in Settings. Keys can be changed there too.'));
    draw();
}

function entryForm(body, entry, ctx) {
    const note = h('p', { class: 'bad', role: 'alert' });
    const inputs = entry.fields.map((field) => h('input', {
        type: field.kind === 'secret' ? 'password' : 'text', 'aria-label': field.label, 'data-field': field.id,
        placeholder: field.help || '', autocomplete: 'off',
    }));
    const action = entry.action || 'add';
    const add = async () => {
        note.textContent = '';
        try {
            const values = Object.fromEntries(inputs.map((input) => [input.dataset.field, input.value]));
            const built = entry.kind === 'preset'
                ? await api('/api/preset', { name: entry.id, values }) : await api('/api/gallery', { id: entry.id, values });
            await submit(body, built.name || entry.id, built.config, () => entryForm(body, entry, ctx), ctx,
                entry.id === 'whatsapp' ? 'Now press Start bridge on the WhatsApp card.' : '', action);
        } catch (error) {
            note.textContent = error.message;
        }
    };
    show(body,
        ctx.back === false ? null : h('button', { class: 'link', onclick: () => ctx.select('pick') }, '← All tools'),
        h('h3', {}, entry.title), entry.description ? h('p', { class: 'mute' }, entry.description) : null,
        entry.steps?.length ? h('ol', {}, entry.steps.map((step) => h('li', {}, step))) : null,
        ...entry.fields.flatMap((field, index) => [h('small', {}, field.label), inputs[index]]),
        note,
        h('div', { class: 'actions' }, h('button', { class: 'primary', onclick: add }, entry.button || (entry.fields.length ? 'Add' : `Add ${entry.title}`))));
    if (inputs[0]) inputs[0].focus();
}

/** Add or change a server, follow the job, and say in plain words what happened. */
async function submit(body, name, config, again, ctx, after = '', action = 'add') {
    const dialog = $('#add');
    const changing = action === 'update';
    const fail = (text, detail) => show(body,
        h('h3', { class: 'bad' }, changing ? 'It was not changed' : 'It was not added'), h('p', {}, text),
        detail ? h('pre', {}, detail) : null,
        h('div', { class: 'actions' }, h('button', { class: 'primary', onclick: again }, 'Back')));
    show(body, h('div', { class: 'spinner' }), h('h3', {}, changing ? `Updating ${name}…` : `Adding ${name}…`), h('p', { class: 'mute' }, data.state.can_confirm
        ? 'A Windows window will ask you to confirm. Answer it, then wait while the server is checked.'
        : 'Confirmation windows are Windows only, so this will be declined.'));
    try {
        await api(`/api/mcp/${action}`, { name, config });
    } catch (error) {
        return fail(error.message);
    }
    let job;
    try {
        do {
            await sleep(700);
            if (!dialog.open) return;
            job = (await api('/api/mcp')).job;
        } while (job?.running);
    } catch (error) {
        return fail(`Lost contact with the dashboard. ${error.message}`);
    }
    data.found = null;
    await refresh(true);
    const step = (job?.report || []).find((item) => item.name === name);
    if (step?.status === 'ready') {
        const tools = (data.state.servers.find((server) => server.id === name)?.tools || []).map((tool) => tool.name);
        toast(changing ? `${name} updated` : `${name} added`);
        return show(body,
            h('div', { class: 'done-mark' }, icon('check')),
            h('h3', { class: 'good' }, changing ? `${name} is updated` : `${name} is ready`),
            h('p', {}, tools.length ? `Found ${plural(tools.length, 'tool')}: ${tools.slice(0, 8).join(', ')}${tools.length > 8 ? ', …' : ''}` : 'It started, but offers no tools yet.'),
            after ? h('p', {}, after) : null,
            h('p', { class: 'mute' }, 'Apps connected to JarvisMCP can use it within seconds.'),
            h('div', { class: 'actions' },
                h('button', { class: 'primary', onclick: () => dialog.close() }, 'Done'),
                ctx.again && !changing ? h('button', { onclick: ctx.again }, 'Add another') : null));
    }
    if (step?.status === 'cancelled' || (!step && !job?.error)) return fail('The confirmation window was answered No, or timed out, so nothing was changed.');
    const raw = step?.error || job?.error || '';
    return fail(`${explain(raw)}${step?.kept_old ? ' The old settings were put back.' : ''}`, raw);
}

/** A server found in a paste or in another app, with a box for every placeholder. */
function preparedServer(server, body, again, ctx) {
    const name = h('input', { value: server.name, 'aria-label': 'Server name' });
    const fills = (server.placeholders || []).map((placeholder) => ({
        placeholder,
        input: h('input', { type: /key|token|secret|pass/i.test(placeholder) ? 'password' : 'text', 'aria-label': placeholder, autocomplete: 'off' }),
    }));
    const config = h('textarea', { 'aria-label': 'Server settings' });
    config.value = JSON.stringify(server.config, null, 2);
    const note = h('p', { class: 'bad', role: 'alert' });
    const add = async () => {
        note.textContent = '';
        const empty = fills.find(({ input }) => !input.value.trim());
        if (empty) { note.textContent = `Fill in ${empty.placeholder} first.`; return; }
        // In JSON text, so a value with quotes or backslashes stays valid.
        const inside = (text) => JSON.stringify(text).slice(1, -1);
        let text = config.value;
        fills.forEach(({ placeholder, input }) => { text = text.split(inside(placeholder)).join(inside(input.value.trim())); });
        let parsed;
        try { parsed = JSON.parse(text); } catch { note.textContent = 'The settings under Advanced are not valid JSON.'; return; }
        await submit(body, name.value.trim(), parsed, again, ctx);
    };
    return h('div', { class: 'found' },
        h('small', {}, 'Name'), name,
        server.problem ? h('p', { class: 'bad' }, server.problem) : null,
        ...fills.flatMap(({ placeholder, input }) => [h('small', {}, `Your value for ${placeholder}`), input]),
        h('details', {}, h('summary', {}, 'Advanced: the settings as JSON'), config),
        note,
        h('div', { class: 'actions' }, h('button', { class: 'primary', disabled: Boolean(server.problem), onclick: add }, 'Add this server')));
}

function pasteTab(body, ctx) {
    const text = h('textarea', { placeholder: 'Paste whatever the server’s page gives you: a JSON block, a web address, or a command such as npx -y some-server', 'aria-label': 'Server definition' });
    const found = h('div', {});
    const note = h('p', { class: 'bad', role: 'alert' });
    const preview = async () => {
        note.textContent = '';
        try {
            const { servers } = await api('/api/mcp-paste', { text: text.value });
            found.replaceChildren(...servers.map((server) => preparedServer(server, body, () => pasteTab(body, ctx), ctx)));
        } catch (error) {
            found.replaceChildren();
            note.textContent = error.message;
        }
    };
    text.addEventListener('paste', () => setTimeout(preview, 0));
    show(body,
        h('p', { class: 'mute' }, 'Most servers show a block like this in their README. Paste it as it is; JarvisMCP finds the parts and asks only for the values you need to fill in.'),
        text, note, found, h('div', { class: 'actions' }, h('button', { onclick: preview }, 'Read it')));
}

// ---- tools already set up in other apps

function openImport() {
    const body = h('div', { class: 'wizard' });
    openDialog('Bring in tools from your other apps',
        h('p', { class: 'mute' }, 'Apps such as Claude Code, Copilot and VS Code each keep their own list of tools. Bring one in here and every app connected to JarvisMCP can use it. Those apps’ own settings are only read, never changed.'),
        body, SAFETY());
    importList(body, { again: () => importList(body, {}), back: false });
}

async function importList(body, ctx) {
    ctx.again = () => importList(body, ctx);
    show(body, h('div', { class: 'spinner' }), h('p', { class: 'mute' }, 'Looking in Claude Code, Copilot CLI, OpenCode and VS Code…'));
    let servers;
    try {
        ({ servers } = await api('/api/import'));
    } catch (error) {
        return show(body, h('p', { class: 'bad' }, error.message));
    }
    const fresh = servers.filter((server) => !server.added);
    const choose = async (server) => {
        try {
            const item = await api('/api/import', { id: server.id });
            show(body, h('button', { class: 'link', onclick: () => importList(body, ctx) }, '← Back to the list'),
                preparedServer(item, body, () => importList(body, ctx), ctx));
        } catch (error) {
            body.prepend(h('p', { class: 'bad', role: 'alert' }, error.message));
        }
    };
    show(body,
        h('p', {}, fresh.length ? `Found ${plural(fresh.length, 'tool')} you don’t have here yet:` : servers.length
            ? 'Everything found in your other apps is already here.' : 'No tools were found in those apps.'),
        ...fresh.map((server) => h('div', { class: 'found' },
            h('div', { class: 'row' }, h('b', {}, server.name), h('small', {}, `from ${server.from}`)),
            h('p', {}, h('small', { class: 'code' }, server.summary)),
            server.problem ? h('p', { class: 'warn' }, server.problem) : null,
            h('div', { class: 'actions' }, h('button', { class: 'primary', onclick: () => choose(server) }, 'Bring in')))));
}

// ---------------------------------------------------------------- settings

function openScoped(entry) {
    const body = h('div', { class: 'wizard' });
    const ctx = { back: false, again: () => openScoped(entry) };
    openDialog(`Add a ${entry.scope.toLowerCase()}`, body);
    entryForm(body, { ...entry, kind: 'gallery', button: `Add this ${entry.scope.toLowerCase()}` }, ctx);
}

function openKeys(item) {
    const body = h('div', { class: 'wizard' });
    const preset = data.state.presets.some((candidate) => candidate.name === item.server);
    openDialog(`Change the ${item.title} key`, body);
    entryForm(body, {
        kind: preset ? 'preset' : 'gallery', id: item.server, title: item.title, action: 'update', button: 'Save',
        description: 'The old key is replaced after you confirm. If the new one doesn’t work, the old one is put back.',
        fields: item.fields.map((field) => ({ ...field, kind: 'secret' })), steps: [],
    }, { back: false });
}

function drawSettings(section) {
    const state = data.state;
    const theme = jmTheme.get('theme');
    const choose = (key, value) => () => { jmTheme.set(key, value); render(true); };
    const pressed = (key, value) => h('button', { 'aria-pressed': String(jmTheme.get(key) === value), onclick: choose(key, value) }, value[0].toUpperCase() + value.slice(1));
    const motionOn = jmTheme.get('motion') !== 'off';
    const remove = (name) => act('job', async () => {
        await api('/api/mcp/remove', { name });
        toast(`${name} removed`);
    });
    const row = (title, text, ...actions) => h('div', { class: 'setting' },
        h('div', { class: 'what' }, h('p', {}, h('b', {}, title)), text ? h('p', { class: 'mute' }, text) : null), h('div', { class: 'actions' }, actions));
    show(section,
        heading('Settings', 'How the dashboard looks, which folders tools may use, and your keys.'),
        h('div', { class: 'stack' },
            h('div', { class: 'card' }, h('h2', {}, 'Appearance'),
                row('Theme', 'Follows your computer unless you choose.', h('div', { class: 'seg', role: 'group', 'aria-label': 'Theme' }, ['system', 'light', 'dark'].map((value) => pressed('theme', value)))),
                row('Accent colour', '', h('div', { class: 'swatches', role: 'group', 'aria-label': 'Accent colour' },
                    ['indigo', 'blue', 'teal', 'rose', 'amber', 'violet'].map((value) => {
                        const swatch = h('button', { class: 'swatch', 'aria-label': value, title: value, 'aria-pressed': String(jmTheme.get('accent') === value), onclick: choose('accent', value) });
                        swatch.style.background = `linear-gradient(135deg, ${{ indigo: '#5b5bf0', blue: '#2f7fe6', teal: '#0e9f8c', rose: '#e0457b', amber: '#d98a0b', violet: '#8a4de8' }[value]}, ${{ indigo: '#a45bf0', blue: '#2fc4e6', teal: '#5fd16c', rose: '#f08a3c', amber: '#e5584a', violet: '#e04de0' }[value]})`;
                        return swatch;
                    }))),
                row('Animations', 'Turn off if you prefer a still page. Your system’s reduced-motion setting is always respected.',
                    h('button', { class: 'switch', role: 'switch', 'aria-checked': String(motionOn), 'aria-label': 'Animations', onclick: () => { jmTheme.set('motion', motionOn ? 'off' : 'on'); render(true); } }))),
            h('div', { class: 'card' }, h('h2', {}, 'Folders and repositories'),
                h('p', { class: 'mute' }, 'Where file and Git tools are allowed to work. They can’t reach outside what you add here.'),
                state.folders.length ? state.folders.map((item) => row(item.path, `${item.kind} tools · server “${item.server}”`,
                    h('button', { class: 'danger', disabled: running(), onclick: () => remove(item.server) }, 'Remove')))
                    : h('p', { class: 'mute' }, 'None yet.'),
                h('div', { class: 'actions' }, state.scoped.map((entry) => h('button', {
                    disabled: Boolean(entry.problem) || running(), title: entry.problem || '', onclick: () => openScoped(entry),
                }, `+ Add a ${entry.scope.toLowerCase()} for ${entry.title}`)))),
            h('div', { class: 'card' }, h('h2', {}, 'Keys and logins'),
                state.keys.length ? state.keys.map((item) => row(item.title, item.fields.map((field) => field.label).join(', '),
                    h('button', { disabled: running(), onclick: () => openKeys(item) }, 'Change')))
                    : h('p', { class: 'mute' }, 'Tools you add that need a key or token appear here, so you can replace them without starting over.')),
            h('div', { class: 'card' }, h('h2', {}, 'Tools in your other apps'),
                row('Bring them in', 'Claude Code, Copilot, OpenCode and VS Code each keep their own list of tools. See what they have and add any of it here.',
                    h('button', { onclick: () => openImport() }, 'Look for tools'))),
            h('div', { class: 'card' }, h('h2', {}, 'About'),
                h('dl', { class: 'kv' },
                    h('dt', {}, 'Version'), h('dd', {}, state.about.version),
                    h('dt', {}, 'Servers file'), h('dd', {}, state.about.servers_file),
                    h('dt', {}, 'This page'), h('dd', {}, location.host),
                    h('dt', {}, 'Confirmations'), h('dd', {}, state.can_confirm ? 'Windows asks before anything is added or loosened.' : 'Not available on this system, so additions are declined.')))));
}

// ---------------------------------------------------------------- tools

const LEVEL_NAMES = { default: 'Default', allow: 'Allow', ask: 'Ask', block: 'Block' };
const LEVEL_RANK = { block: 0, ask: 1, allow: 2, default: 3 };
const SORTS = {
    name: ['Name A–Z', (a, b) => a.name.localeCompare(b.name)],
    'name-desc': ['Name Z–A', (a, b) => b.name.localeCompare(a.name)],
    permission: ['Permission: strictest first', (a, b) => LEVEL_RANK[a.level || 'default'] - LEVEL_RANK[b.level || 'default'] || a.name.localeCompare(b.name)],
    access: ['Read-only first', (a, b) => Number(b.read) - Number(a.read) || a.name.localeCompare(b.name)],
};

const setLevel = (tools, level) => act('permissions', async () => {
    await api('/api/permissions', { tools: tools.map(({ server, name }) => ({ server, tool: name })), level });
    view.selected.clear();
});

/** One server: its status and controls, then every tool it offers with its permission. */
function drawServerPage(section, id) {
    const server = data.state.servers.find((candidate) => candidate.id === id);
    if (!server) { location.hash = 'servers'; return; }
    const [label, tone] = server.shared ? (STATUS[server.status] || [server.status, 'mute']) : ['Not shared', 'warn'];
    const change = (action) => act('job', () => api(`/api/mcp/${action}`, { name: id }));
    const tools = server.tools.map((tool) => ({ ...tool, server: id, on: server.on }));
    const body = h('div', { class: 'card scroll' });
    const bulk = h('div', { class: 'bar' });
    const key = (tool) => `${tool.server}__${tool.name}`;
    const shownTools = () => tools.filter((tool) => (!view.level || (tool.level || 'default') === view.level)
        && `${tool.name} ${tool.description}`.toLowerCase().includes(view.search.toLowerCase()))
        .sort(SORTS[view.sort][1]);

    const drawBulk = () => {
        const chosen = tools.filter((tool) => view.selected.has(key(tool)));
        bulk.replaceChildren(h('span', { class: 'mute' }, chosen.length ? `${chosen.length} selected. Set to:` : 'Tick tools to set several at once.'),
            ...(chosen.length ? Object.entries(LEVEL_NAMES).map(([level, text]) => h('button', { onclick: () => setLevel(chosen, level) }, text)) : []));
    };
    const drawList = () => {
        const shown = shownTools();
        const all = h('input', {
            type: 'checkbox', 'aria-label': 'Select all shown tools',
            onchange: (event) => { shown.forEach((tool) => view.selected[event.target.checked ? 'add' : 'delete'](key(tool))); drawList(); drawBulk(); },
        });
        all.checked = shown.length > 0 && shown.every((tool) => view.selected.has(key(tool)));
        show(body, shown.length ? h('table', {},
            h('thead', {}, h('tr', {}, h('th', {}, all), h('th', {}, 'Tool'), h('th', {}, 'What it does'), h('th', {}, 'Type'), h('th', {}, 'Permission'))),
            h('tbody', {}, shown.map((tool) => {
                const select = h('select', {
                    'aria-label': `Permission for ${tool.name}`,
                    onchange: (event) => { event.target.blur(); setLevel([tool], event.target.value); },
                }, Object.entries(LEVEL_NAMES).map(([level, text]) => h('option', { value: level },
                    level === 'default' ? `Default (${tool.read ? 'runs' : 'guarded'})` : text)));
                select.value = tool.level || 'default';
                return h('tr', {},
                    h('td', {}, h('input', {
                        type: 'checkbox', 'aria-label': `Select ${tool.name}`, checked: view.selected.has(key(tool)),
                        onchange: (event) => { view.selected[event.target.checked ? 'add' : 'delete'](key(tool)); drawBulk(); },
                    })),
                    h('td', { class: 'name' }, tool.name),
                    h('td', {}, h('small', { title: tool.description }, tool.description.split('\n')[0].slice(0, 140))),
                    h('td', {}, h('span', { class: `badge ${tool.read ? 'good' : 'warn'}` }, tool.read ? 'Reads' : 'Changes')),
                    h('td', {}, select));
            }))) : h('p', { class: 'mute' }, tools.length ? 'No tool matches.'
            : server.on ? 'No tools yet. The server may still be starting, or it failed: see above.' : 'This server is off, so its tools are hidden.'));
    };
    const pick = (text, value, options, apply) => {
        const select = h('select', { 'aria-label': text, onchange: (event) => { apply(event.target.value); drawList(); } },
            options.map(([option, name]) => h('option', { value: option }, name)));
        select.value = value;
        return select;
    };
    show(section,
        h('a', { class: 'back', href: '#servers' }, '← All servers'),
        h('div', { class: 'head' },
            h('div', {}, h('h1', {}, id), h('p', { class: 'mute' }, `${server.builtin ? 'Built in' : 'Added by you'} · ${plural(tools.length, 'tool')}`)),
            h('div', { class: 'actions' },
                h('span', { class: `badge ${tone}` }, label),
                h('button', {
                    class: 'switch', role: 'switch', 'aria-checked': String(server.on), 'aria-label': `${id} for harnesses`,
                    onclick: () => act(`switch-${id}`, () => api('/api/switch', { server: id, on: !server.on })),
                }),
                server.on ? h('button', { onclick: () => change('restart'), disabled: running() }, 'Restart') : null,
                server.builtin ? null : h('button', {
                    class: 'danger', disabled: running(),
                    onclick: () => act('job', async () => { await api('/api/mcp/remove', { name: id }); toast(`${id} removed`); location.hash = 'servers'; }),
                }, 'Remove'))),
        h('div', { class: 'stack' },
            server.warning ? h('p', { class: 'warn' }, server.warning) : null,
            server.error ? h('pre', {}, server.error) : null,
            bridgePanel(id),
            h('div', { class: 'bar' },
                h('input', { type: 'search', placeholder: 'Search this server’s tools', 'aria-label': 'Search tools', value: view.search, oninput: (event) => { view.search = event.target.value; drawList(); } }),
                pick('Permission', view.level, [['', 'Any permission'], ...Object.entries(LEVEL_NAMES)], (value) => { view.level = value; }),
                pick('Sort', view.sort, Object.entries(SORTS).map(([option, [name]]) => [option, `Sort: ${name}`]), (value) => { view.sort = value; })),
            bulk, body));
    drawBulk();
    drawList();
}

// ---------------------------------------------------------------- connect

const STATES = {
    connected: ['Connected', 'good'], other: ['Points elsewhere', 'warn'], not_connected: ['Not connected', 'mute'],
    not_installed: ['Not found', 'mute'], unreadable: ['Settings unreadable', 'bad'],
};

function drawConnect(section) {
    const info = data.connections;
    if (!info) return;
    const change = (harness, action) => act(`connect-${harness}`, () => api('/api/connect', { harness, action, ask: view.ask }));
    const ask = h('input', { type: 'checkbox', checked: view.ask, onchange: (event) => { view.ask = event.target.checked; event.target.blur(); refresh(true); } });
    section.replaceChildren(
        heading('Connect', 'Connect each harness once. Servers you add later appear in it by themselves.'),
        h('div', { class: 'stack' },
            h('label', {}, ask, ' Ask me before a tool changes or sends something (otherwise those are refused)'),
            h('div', { class: 'grid' }, info.harnesses.map((harness) => {
                const [label, tone] = STATES[harness.state];
                const connected = ['connected', 'other'].includes(harness.state);
                const differs = harness.state === 'connected' && (harness.writes === 'ask') !== view.ask;
                const busy = view.busy.has(`connect-${harness.id}`);
                return h('div', { class: 'card', 'data-harness': harness.id },
                    h('div', { class: 'row' }, h('h3', {}, harness.name), h('span', { class: `badge ${tone}` }, label)),
                    h('p', {}, h('small', {}, harness.state === 'connected' ? (harness.writes === 'ask' ? 'Asks before writes.' : 'Writes are refused.') : harness.detail)),
                    h('p', {}, h('small', {}, harness.path)),
                    h('div', { class: 'actions' },
                        harness.state === 'unreadable' || (harness.state === 'connected' && !differs) ? null
                            : h('button', { class: 'primary', disabled: busy || harness.state === 'not_installed', onclick: () => change(harness.id, 'connect') },
                                differs ? 'Update' : harness.state === 'other' ? 'Replace' : 'Connect'),
                        connected ? h('button', { disabled: busy, onclick: () => change(harness.id, 'disconnect') }, 'Disconnect') : null),
                    busy ? h('p', { class: 'mute' }, 'Answer the Windows confirmation window.') : null);
            })),
            h('div', { class: 'card' }, h('h2', {}, 'Any other app'),
                h('p', { class: 'mute' }, 'Add this to its MCP settings.'),
                h('pre', {}, info.snippet),
                h('button', { onclick: (event) => navigator.clipboard.writeText(info.snippet).then(() => { event.target.textContent = 'Copied'; }) }, 'Copy')),
            h('small', {}, 'Restart a harness after connecting it.')));
}

setUpChrome();
window.addEventListener('hashchange', () => refresh(true));
refresh(true);
setInterval(() => { if (!document.hidden && !$('#add').open) refresh(); }, 3000);
