/* The JarvisMCP dashboard. Server names, tool descriptions and results come from other
   programs, so everything is put on the page as text, never as HTML. */

'use strict';

const $ = (selector) => document.querySelector(selector);

function h(tag, props = {}, ...children) {
    const svg = ['svg', 'rect', 'text', 'title', 'path'].includes(tag);
    const node = svg ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
        if (value === false || value === null || value === undefined) continue;
        if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value === true ? '' : value);
    }
    node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
    return node;
}

const data = { state: null, usage: null, job: null, connections: null };
const view = { search: '', server: '', level: '', selected: new Set(), openCall: null, outcome: '', ask: true, silent: true, busy: new Set() };
const drawn = {};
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

const PAGES = ['overview', 'servers', 'tools', 'connect'];
const page = () => (PAGES.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'overview');
const allTools = () => (data.state?.servers || []).flatMap((server) => server.tools.map((tool) => ({ ...tool, server: server.id, on: server.on })));
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

async function refresh(force = false) {
    try {
        const jobs = [
            api('/api/state').then((value) => { data.state = value; }),
            api('/api/mcp').then((value) => { data.job = value.job; }),
        ];
        if (page() === 'overview') jobs.push(api('/api/usage').then((value) => { data.usage = value; }));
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
    if (!data.state) return;
    const section = $(`#${name}`);
    const focused = section.contains(document.activeElement) && ['SELECT', 'INPUT'].includes(document.activeElement.tagName);
    const snapshot = JSON.stringify([data.state, data.job, name === 'overview' ? data.usage : null, name === 'connect' ? data.connections : null]);
    if (!force && (focused || drawn[name] === snapshot)) return;
    drawn[name] = snapshot;
    ({ overview: drawOverview, servers: drawServers, tools: drawTools, connect: drawConnect })[name](section);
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
        h('svg', { viewBox: '0 0 560 150', role: 'img', 'aria-label': 'Tool calls per day' }, bars));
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
    const stat = (value, label) => h('div', { class: 'card stat' }, h('b', {}, value), h('span', { class: 'mute' }, label));
    const shown = view.outcome ? calls.filter((call) => call.outcome === view.outcome) : calls;
    section.replaceChildren(
        heading('Overview', 'What your harnesses did through JarvisMCP.'),
        h('div', { class: 'stack' },
            h('div', { class: 'stats' },
                stat(week.length, 'calls in the last 7 days'),
                stat(ran ? `${Math.round((count('succeeded') / ran) * 100)}%` : '–', 'of calls that ran succeeded'),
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
            h('button', { class: 'primary', onclick: openAdd, disabled: running() }, '+ Add server')),
        job ? h('p', { class: problem || job.error ? 'warn' : 'mute' }, running()
            ? `Working on ${job.action}… If a Windows window asks you to confirm, answer it.`
            : job.error || (problem ? `${problem.name}: ${problem.status} ${problem.error || ''}` : `Last ${job.action} finished.`)) : null,
        presetCards(),
        h('div', { class: 'grid' }, data.state.servers.map((server) => {
            const [label, tone] = server.shared ? (STATUS[server.status] || [server.status, 'mute']) : ['Not shared', 'warn'];
            return h('div', { class: 'card', 'data-server': server.id },
                h('div', { class: 'row' }, h('h3', {}, server.id),
                    h('button', {
                        class: 'switch', role: 'switch', 'aria-checked': String(server.on), 'aria-label': `${server.id} for harnesses`,
                        onclick: () => act(`switch-${server.id}`, () => api('/api/switch', { server: server.id, on: !server.on })),
                    })),
                h('p', {}, h('span', { class: `badge ${tone}` }, label), ' ', h('small', {}, server.builtin ? 'Built in' : 'Added by you')),
                h('p', { class: 'mute' }, server.on && server.tools.length ? plural(server.tools.length, 'tool') : ''),
                server.warning ? h('p', { class: 'warn' }, server.warning) : null,
                server.error ? h('pre', {}, server.error) : null,
                bridgePanel(server.id),
                h('div', { class: 'actions' },
                    server.tools.length ? h('button', { onclick: () => { view.server = server.id; location.hash = 'tools'; } }, 'View tools') : null,
                    server.on ? h('button', { onclick: () => change('restart', server.id), disabled: running() }, 'Restart') : null,
                    server.builtin ? null : h('button', { class: 'danger', onclick: () => change('remove', server.id), disabled: running() }, 'Remove')));
        })));
}

function presetCards() {
    const waiting = data.state.presets.filter((preset) => !preset.added);
    if (!waiting.length) return null;
    return h('div', { class: 'grid presets' }, waiting.map((preset) => h('div', { class: 'card', 'data-preset': preset.name },
        h('div', { class: 'row' }, h('h3', {}, preset.title), h('span', { class: 'badge mute' }, 'Built in, not set up')),
        h('p', { class: 'mute' }, preset.description),
        preset.problem ? h('p', { class: 'warn' }, preset.problem) : null,
        h('div', { class: 'actions' }, h('button', {
            class: 'primary', disabled: Boolean(preset.problem) || running(), onclick: () => openPreset(preset),
        }, 'Set up')))));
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

function openPreset(preset) {
    const dialog = $('#add');
    const note = h('p', { class: 'bad', role: 'alert' });
    const inputs = preset.fields.map((field) => h('input', { type: 'password', 'data-field': field.id, 'aria-label': field.label, autocomplete: 'off' }));
    const add = async () => {
        note.textContent = '';
        try {
            const values = Object.fromEntries(inputs.map((input) => [input.dataset.field, input.value]));
            const { config } = await api('/api/preset', { name: preset.name, values });
            await api('/api/mcp/add', { name: preset.name, config });
            dialog.close();
            await refresh(true);
        } catch (error) {
            note.textContent = error.message;
        }
    };
    dialog.replaceChildren(
        h('h2', {}, `Set up ${preset.title}`),
        h('ol', {}, preset.steps.map((step) => h('li', {}, step))),
        ...preset.fields.flatMap((field, index) => [h('small', {}, field.label), inputs[index]]),
        note,
        h('p', {}, h('small', {}, 'Windows will ask you to confirm.')),
        h('div', { class: 'actions' }, h('button', { class: 'primary', onclick: add }, 'Add'), h('button', { onclick: () => dialog.close() }, 'Close')));
    dialog.showModal();
}

function openAdd() {
    const dialog = $('#add');
    const text = h('textarea', { placeholder: 'Paste the JSON block, web address or command from the server’s README', 'aria-label': 'Server definition' });
    const found = h('div', {});
    const note = h('p', { class: 'bad', role: 'alert' });
    const preview = async () => {
        note.textContent = '';
        try {
            const { servers } = await api('/api/mcp-paste', { text: text.value });
            found.replaceChildren(...servers.map(preparedServer));
        } catch (error) {
            found.replaceChildren();
            note.textContent = error.message;
        }
    };
    const preparedServer = (server) => {
        const name = h('input', { value: server.name, 'aria-label': 'Server name' });
        const config = h('textarea', { 'aria-label': 'Server settings' });
        config.value = JSON.stringify(server.config, null, 2);
        const add = h('button', {
            class: 'primary', disabled: Boolean(server.problem), onclick: async () => {
                note.textContent = '';
                try {
                    await api('/api/mcp/add', { name: name.value.trim(), config: JSON.parse(config.value) });
                    dialog.close();
                    await refresh(true);
                } catch (error) {
                    note.textContent = error.message;
                }
            },
        }, 'Add this server');
        return h('div', { class: 'found' }, h('small', {}, 'Name'), name,
            server.placeholders?.length ? h('p', { class: 'warn' }, `Replace the placeholder values first: ${server.placeholders.join(', ')}`) : null,
            server.problem ? h('p', { class: 'bad' }, server.problem) : null,
            h('small', {}, 'Settings (edit here to fill in keys)'), config, add);
    };
    dialog.replaceChildren(
        h('h2', {}, 'Add an MCP server'),
        text,
        h('p', {}, h('small', {}, `Add only servers you trust: they run on this computer as you. ${data.state.can_confirm
            ? 'Windows will ask you to confirm.'
            : 'Confirmation windows are Windows only, so adding is declined on this system.'} Keys are saved unencrypted in the servers file.`)),
        note, found,
        h('div', { class: 'actions' }, h('button', { onclick: preview }, 'Preview'), h('button', { onclick: () => dialog.close() }, 'Close')));
    text.addEventListener('paste', () => setTimeout(preview, 0));
    dialog.showModal();
}

// ---------------------------------------------------------------- tools

const LEVEL_NAMES = { default: 'Default', allow: 'Allow', ask: 'Ask', block: 'Block' };

const setLevel = (tools, level) => act('permissions', async () => {
    await api('/api/permissions', { tools: tools.map(({ server, name }) => ({ server, tool: name })), level });
    view.selected.clear();
});

function drawTools(section) {
    const tools = allTools();
    const list = h('div', { class: 'card scroll' });
    const bulk = h('div', { class: 'bar' });
    const shownTools = () => tools.filter((tool) => (!view.server || tool.server === view.server)
        && (!view.level || (tool.level || 'default') === view.level)
        && `${tool.server} ${tool.name} ${tool.description}`.toLowerCase().includes(view.search.toLowerCase()));
    const key = (tool) => `${tool.server}__${tool.name}`;

    const drawBulk = () => {
        const chosen = tools.filter((tool) => view.selected.has(key(tool)));
        bulk.replaceChildren(h('span', { class: 'mute' }, chosen.length ? `${chosen.length} selected. Set to:` : 'Select tools to set several at once.'),
            ...(chosen.length ? Object.entries(LEVEL_NAMES).map(([level, label]) => h('button', { onclick: () => setLevel(chosen, level) }, label)) : []));
    };
    const drawList = () => {
        const shown = shownTools();
        const all = h('input', {
            type: 'checkbox', 'aria-label': 'Select all shown tools',
            onchange: (event) => { shown.forEach((tool) => view.selected[event.target.checked ? 'add' : 'delete'](key(tool))); drawList(); drawBulk(); },
        });
        all.checked = shown.length > 0 && shown.every((tool) => view.selected.has(key(tool)));
        list.replaceChildren(shown.length ? h('table', {},
            h('thead', {}, h('tr', {}, h('th', {}, all), h('th', {}, 'Tool'), h('th', {}, 'What it does'), h('th', {}, 'Permission'))),
            h('tbody', {}, shown.map((tool) => {
                const select = h('select', {
                    'aria-label': `Permission for ${tool.server} ${tool.name}`,
                    onchange: (event) => { event.target.blur(); setLevel([tool], event.target.value); },
                }, Object.entries(LEVEL_NAMES).map(([level, label]) => h('option', { value: level },
                    level === 'default' ? `Default (${tool.read ? 'runs' : 'guarded'})` : label)));
                select.value = tool.level || 'default';
                return h('tr', {},
                    h('td', {}, h('input', {
                        type: 'checkbox', 'aria-label': `Select ${tool.name}`, checked: view.selected.has(key(tool)),
                        onchange: (event) => { view.selected[event.target.checked ? 'add' : 'delete'](key(tool)); drawBulk(); },
                    })),
                    h('td', { class: 'name' }, h('small', {}, tool.server), h('div', {}, tool.name)),
                    h('td', {}, h('small', { title: tool.description }, tool.description.split('\n')[0].slice(0, 140))),
                    h('td', {}, select));
            }))) : h('p', { class: 'mute' }, tools.length ? 'No tool matches.' : 'No tools yet. Servers are still being checked, or all are off.'));
    };
    const pick = (label, value, options, apply) => {
        const select = h('select', { 'aria-label': label, onchange: (event) => { apply(event.target.value); drawList(); } },
            options.map(([option, text]) => h('option', { value: option }, text)));
        select.value = value;
        return select;
    };
    section.replaceChildren(
        heading('Tools', 'Guarded tools are refused, or ask first, depending on how the harness was connected.'),
        h('div', { class: 'bar' },
            h('input', { type: 'search', placeholder: 'Search tools', 'aria-label': 'Search tools', value: view.search, oninput: (event) => { view.search = event.target.value; drawList(); } }),
            pick('Server', view.server, [['', 'All servers'], ...data.state.servers.filter((s) => s.tools.length).map((s) => [s.id, s.id])], (value) => { view.server = value; }),
            pick('Permission', view.level, [['', 'Any permission'], ...Object.entries(LEVEL_NAMES)], (value) => { view.level = value; })),
        bulk, list);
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

window.addEventListener('hashchange', () => refresh(true));
refresh(true);
setInterval(() => { if (!document.hidden && !$('#add').open) refresh(); }, 3000);
