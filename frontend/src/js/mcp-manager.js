/**
 * Add, sync, restart and remove MCP servers from the Tools page.
 *
 * A self-contained module: it talks only to /api/mcp and decorates what ToolsScreen
 * renders. Without this file the Tools page still works, just without these controls.
 */

const MCP_POLL_MS = 700;

const MCP_JOB_TITLES = {
    sync: ['Syncing tools', 'Sync finished'],
    add: ['Adding MCP', 'Add finished'],
    remove: ['Removing MCP', 'Remove finished'],
    restart: ['Restarting MCP', 'Restart finished'],
};

const MCP_STEP_TEXT = {
    queued: () => 'Queued',
    confirm: () => 'Answer the Windows pop-up (it may be behind this window). No answer in 2 minutes means No.',
    connecting: () => 'Connecting and reading its tools. This can take a minute the first time.',
    waiting: () => 'Waiting for the current chat request to finish',
    indexing: (step) => `Profiling and indexing ${mcpCount(step.tools, 'tool')}`,
    ready: (step) => mcpResultText(step),
    failed: (step) => step.error || 'Failed',
    cancelled: () => 'Not confirmed, so nothing was changed',
    removed: () => 'Removed',
};

function mcpEscape(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);
}

function mcpCount(number, word) {
    return `${number} ${word}${number === 1 ? '' : 's'}`;
}

function mcpResultText(step) {
    const parts = [mcpCount(step.tools ?? 0, 'tool')];
    ['added', 'changed', 'removed'].forEach((key) => {
        if (step[key]) parts.push(`${step[key]} ${key}`);
    });
    if (!step.added && !step.changed && !step.removed) parts.push('no changes');
    if (step.skipped?.length) parts.push(`skipped unusable: ${step.skipped.join(', ')}`);
    if (step.indexed < step.tools) {
        parts.push(`only ${step.indexed} searchable by meaning. Start Ollama and Sync again; keyword search works meanwhile`);
    }
    return parts.join(', ');
}

if (document.documentElement.dataset.mode === 'dashboard') {
    Object.assign(MCP_STEP_TEXT, {
        waiting: () => 'Reading its tools',
        indexing: (step) => `Reading ${mcpCount(step.tools, 'tool')}`,
        switched_off: () => 'Switched off, so not started',
    });
}

class McpManager {
    constructor() {
        this.page = document.getElementById('page-tools');
        this.grid = document.getElementById('tools-grid');
        this.timer = null;
        this.job = null;
        this.addJobId = null;
        this.buildControls();
        this.buildDialog();

        // Registered after ToolsScreen, so the cards exist by the time these run.
        appState.on('mcp_status_changed', () => this.decorateCards());
        appState.on('mcp_toggled', () => this.decorateCards());
        appState.on('page_changed', (page) => {
            // A server can announce new tools by itself.
            if (page === 'tools') appState.refreshMcpStatus();
        });
        this.grid.addEventListener('click', (event) => {
            const button = event.target.closest('[data-mcp-action]');
            if (button) this.start(button.dataset.mcpAction, { name: button.dataset.mcpName });
        });

        this.decorateCards();
        this.poll({ initial: true });
    }

    buildControls() {
        const header = this.page.querySelector('.page-header');
        header.classList.add('mcp-header');
        header.insertAdjacentHTML('beforeend', `
            <div class="mcp-header-actions">
                <button type="button" class="ghost-btn mcp-sync-btn" data-mcp-busy>
                    ${icon('refresh')}<span>Sync tools</span>
                </button>
                <button type="button" class="settings-save-btn mcp-add-btn" data-mcp-busy>+ Add MCP</button>
            </div>
        `);
        header.insertAdjacentHTML('afterend', '<section class="mcp-progress" aria-live="polite" hidden></section>');
        this.progress = this.page.querySelector('.mcp-progress');
        header.querySelector('.mcp-sync-btn').addEventListener('click', () => this.start('sync'));
        header.querySelector('.mcp-add-btn').addEventListener('click', () => this.openDialog());
        this.progress.addEventListener('click', (event) => {
            if (event.target.closest('[data-mcp-dismiss]')) this.progress.hidden = true;
        });
    }

    buildDialog() {
        document.body.insertAdjacentHTML('beforeend', `
            <dialog class="mcp-dialog" aria-labelledby="mcp-dialog-title">
                <form class="mcp-form" autocomplete="off" novalidate>
                    <h2 id="mcp-dialog-title">Add an MCP server</h2>
                    <label for="mcp-paste">Paste what the app or its README gives you</label>
                    <textarea class="input-field" id="mcp-paste" rows="7" spellcheck="false"
                        placeholder="JSON, a web address, or a command"></textarea>
                    <p class="mcp-hint">Any of the three works. JSON with a "url" needs no command, npx or uvx.</p>

                    <div class="mcp-found" hidden>
                        <p class="mcp-found-summary" role="status"></p>
                        <label for="mcp-pick" class="mcp-pick">Which server?</label>
                        <select class="input-field mcp-pick" id="mcp-pick"></select>
                        <label for="mcp-name">Name</label>
                        <input class="input-field" id="mcp-name" name="name" maxlength="24">
                        <div class="mcp-blanks"></div>
                        <p class="mcp-form-message error mcp-problem"></p>
                        <details class="mcp-options">
                            <summary>Options</summary>
                            <label for="mcp-description">What is it for? (optional, helps Jarvis know when to use it)</label>
                            <input class="input-field" id="mcp-description" name="description" maxlength="300"
                                placeholder="My notes, journal and to-do lists">
                            <label class="mcp-check">
                                <input type="checkbox" name="coding_agents">
                                <span>Share with coding agents (Claude, Codex, Copilot). They get its read-only tools and will not ask you before each call.</span>
                            </label>
                        </details>
                    </div>

                    <p class="mcp-hint">Add only servers you trust. Windows will ask you to confirm. Keys are saved unencrypted in data/mcp_servers.json, which git ignores.</p>
                    <p class="mcp-form-message mcp-status" role="status"></p>
                    <div class="mcp-form-actions">
                        <button type="button" class="ghost-btn mcp-close-btn">Close</button>
                        <button type="submit" class="settings-save-btn" data-mcp-busy>Add MCP</button>
                    </div>
                </form>
            </dialog>
        `);
        this.dialog = document.body.querySelector('.mcp-dialog');
        this.form = this.dialog.querySelector('form');
        this.message = this.dialog.querySelector('.mcp-status');
        this.pasteBox = this.dialog.querySelector('#mcp-paste');
        this.found = this.dialog.querySelector('.mcp-found');
        this.picker = this.dialog.querySelector('#mcp-pick');
        this.blanks = this.dialog.querySelector('.mcp-blanks');
        this.resetPaste();
        if (appState.dashboard) {
            // Adding here is for the harnesses, so it is always shared (the server makes sure).
            this.dialog.querySelector('.mcp-check').hidden = true;
            this.dialog.querySelector('.mcp-check').style.display = 'none';
            this.form.querySelector('[type="submit"]').insertAdjacentHTML('beforebegin',
                '<span class="mcp-hint">It will be available to your harnesses.</span>');
        }

        this.dialog.querySelector('.mcp-close-btn').addEventListener('click', () => this.dialog.close());
        this.pasteBox.addEventListener('input', () => {
            clearTimeout(this.readTimer);
            this.readTimer = setTimeout(() => this.readPaste(), 250);
        });
        this.picker.addEventListener('change', () => this.showServer(Number(this.picker.value)));
        this.form.addEventListener('submit', (event) => {
            event.preventDefault();
            this.submit();
        });
    }

    openDialog() {
        this.say('');
        this.dialog.showModal();
        this.pasteBox.focus();
    }

    say(text, failed = false) {
        this.message.textContent = text;
        this.message.classList.toggle('error', failed);
    }

    resetPaste() {
        this.servers = [];
        this.server = null;
        this.readText = null;
        this.found.hidden = true;
    }

    /** Runs as you type or paste, so there is no extra button to find. */
    async readPaste() {
        clearTimeout(this.readTimer);
        const text = this.pasteBox.value;
        if (!text.trim()) {
            this.resetPaste();
            this.say('');
            return false;
        }
        if (text === this.readText && this.server) return true;
        try {
            const res = await fetch('/api/mcp-paste', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ text }),
            });
            if (res.status === 404 || res.status === 405) throw new Error('Restart Jarvis to finish the update, then try again.');
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.error || `Jarvis answered ${res.status}.`);
            if (text !== this.pasteBox.value) return false; // an answer to older text
            if (text === this.readText) return true; // already shown: keep what was typed below

            this.readText = text;
            this.servers = data.servers;
            this.picker.replaceChildren(...this.servers.map((server, index) => new Option(server.name, index)));
            this.dialog.querySelectorAll('.mcp-pick').forEach((node) => { node.hidden = this.servers.length < 2; });
            this.showServer(0);
            this.say('');
            return true;
        } catch (error) {
            if (text !== this.pasteBox.value) return false;
            this.resetPaste();
            this.say(error.message, true);
            return false;
        }
    }

    showServer(index) {
        const server = this.servers[index];
        const { config } = server;
        this.server = server;
        this.found.hidden = false;
        this.form.elements.namedItem('name').value = server.name;
        this.form.elements.namedItem('description').value = config.description || '';
        this.dialog.querySelector('.mcp-problem').textContent = server.problem || '';

        let summary;
        if (config.url) {
            let host = config.url;
            try { host = new URL(config.url).host; } catch { /* reported when adding */ }
            summary = `Found a server at ${host}. No command needed.`;
        } else {
            summary = `Found a server that runs with ${config.command}.`;
        }
        this.dialog.querySelector('.mcp-found-summary').textContent = summary;

        // Ask only for what the pasted text left blank.
        this.blanks.replaceChildren();
        server.placeholders.forEach((token) => this.addBlank(`Replace ${token}`, token));
        const hasKey = Object.keys(config.headers || {}).length > 0 || server.placeholders.length > 0;
        if (config.url && !hasKey) this.addBlank('API key (leave empty if it needs none)', '');
    }

    addBlank(text, token) {
        const label = document.createElement('label');
        const input = document.createElement('input');
        label.textContent = text;
        input.className = 'input-field';
        input.type = /path/i.test(token) ? 'text' : 'password';
        input.autocomplete = 'new-password';
        input.dataset.token = token;
        label.append(input);
        this.blanks.append(label);
    }

    buildRequest() {
        const blanks = new Map();
        let key = '';
        this.blanks.querySelectorAll('input').forEach((input) => {
            const value = input.value.trim();
            if (!input.dataset.token) {
                key = value;
            } else if (!value) {
                input.focus();
                throw new Error(`Fill in "Replace ${input.dataset.token}".`);
            } else {
                blanks.set(input.dataset.token, value);
            }
        });
        const tokens = [...blanks.keys()]
            .sort((a, b) => b.length - a.length)
            .map((token) => token.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&'));
        const fill = (value) => {
            if (Array.isArray(value)) return value.map(fill);
            if (value && typeof value === 'object') {
                return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, fill(item)]));
            }
            if (typeof value !== 'string' || !tokens.length) return value;
            // One pass, so a typed value is never itself substituted.
            return value.replace(new RegExp(tokens.join('|'), 'g'), (token) => blanks.get(token));
        };
        const config = fill(this.server.config);
        if (key) config.headers = { Authorization: /^Bearer\s/i.test(key) ? key : `Bearer ${key}` };
        config.description = this.form.elements.namedItem('description').value.trim();
        config.coding_agents = this.form.elements.namedItem('coding_agents').checked;
        return { name: this.form.elements.namedItem('name').value.trim(), config };
    }

    async submit() {
        try {
            if (!this.pasteBox.value.trim()) throw new Error('Paste the JSON, address or command first.');
            if (!(await this.readPaste())) return; // it already said what is wrong
            const body = this.buildRequest();
            this.say('Starting…');
            this.addJobId = await this.post('add', body);
            this.poll();
        } catch (error) {
            this.say(error.message, true);
        }
    }

    async start(action, body = {}) {
        this.setBusy(true);
        try {
            await this.post(action, body);
            this.poll();
        } catch (error) {
            this.setBusy(false);
            this.showError(error.message);
        }
    }

    async post(action, body) {
        const res = await fetch(`/api/mcp/${action}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || `Jarvis answered ${res.status}.`);
        this.setBusy(true);
        return data.id;
    }

    async poll({ initial = false } = {}) {
        clearTimeout(this.timer);
        try {
            const res = await fetch('/api/mcp', { cache: 'no-store' });
            if (!res.ok) throw new Error(`Jarvis answered ${res.status}.`);
            const { job } = await res.json();
            this.job = job;
            this.setBusy(Boolean(job?.running));
            // A finished job from before this page was opened is old news.
            if (!job || (initial && !job.running)) return;

            this.renderProgress(job);
            if (job.id === this.addJobId) this.followAdd(job);
            if (job.running) {
                this.timer = setTimeout(() => this.poll(), MCP_POLL_MS);
            } else {
                await appState.refreshMcpStatus();
                window.dispatchEvent(new Event('mcp-catalog-changed'));
            }
        } catch (error) {
            this.setBusy(false);
            if (!initial) this.showError(`Lost contact with Jarvis: ${error.message}`);
        }
    }

    followAdd(job) {
        const step = job.report[0];
        const text = job.error || (step ? MCP_STEP_TEXT[step.status]?.(step) : 'Starting…');
        if (job.running) {
            this.say(text);
            return;
        }
        this.addJobId = null;
        if (step?.status === 'ready' && !job.error) {
            this.form.reset();
            this.resetPaste();
            this.say('');
            this.dialog.close();
        } else {
            this.say(text || 'It was not added.', true); // the values stay, to be corrected
        }
    }

    renderProgress(job) {
        const [doing, done] = MCP_JOB_TITLES[job.action] || ['Working', 'Finished'];
        const failed = job.report.filter((step) => step.status === 'failed').length;
        const title = job.running ? `${doing}…` : `${done}${failed ? `, ${failed} failed` : ''}`;
        const rows = job.report.map((step) => `
            <li class="mcp-step ${mcpEscape(step.status)}">
                <strong>${mcpEscape(step.name)}</strong>
                <span>${mcpEscape(MCP_STEP_TEXT[step.status]?.(step) ?? step.status)}</span>
            </li>
        `).join('');
        this.progress.innerHTML = `
            <div class="mcp-progress-title">
                <strong>${mcpEscape(title)}</strong>
                ${job.running ? '' : '<button type="button" class="ghost-btn" data-mcp-dismiss>Dismiss</button>'}
            </div>
            ${job.error ? `<p class="mcp-form-message error">${mcpEscape(job.error)}</p>` : ''}
            <ul>${rows}</ul>
        `;
        this.progress.hidden = false;
    }

    showError(text) {
        this.progress.innerHTML = `
            <div class="mcp-progress-title">
                <p class="mcp-form-message error">${mcpEscape(text)}</p>
                <button type="button" class="ghost-btn" data-mcp-dismiss>Dismiss</button>
            </div>
        `;
        this.progress.hidden = false;
    }

    setBusy(busy) {
        this.busy = busy;
        document.querySelectorAll('[data-mcp-busy]').forEach((button) => { button.disabled = busy; });
    }

    decorateCards() {
        this.grid.querySelector('.mcp-config-error')?.remove();
        if (appState.mcpConfigError) {
            const note = document.createElement('p');
            note.className = 'mcp-config-error';
            note.textContent = `${appState.mcpConfigError} Nothing was removed. Fix the file, then press Sync tools.`;
            this.grid.prepend(note);
        }

        this.grid.querySelectorAll('[data-server-id]').forEach((card) => {
            const server = appState.mcpServers.find((item) => item.id === card.dataset.serverId);
            const managed = server?.managed;
            if (!managed || card.querySelector('.mcp-card-actions')) return;

            const name = mcpEscape(server.id);
            const restartable = ['connected', 'ready', 'failed'].includes(managed.status);
            card.insertAdjacentHTML('beforeend', `
                <div class="mcp-card-actions">
                    <span>${managed.builtin ? 'Built in' : `Added by you${managed.coding_agents ? ', shared with coding agents' : ''}`}</span>
                    ${restartable ? `<button type="button" class="ghost-btn" data-mcp-busy data-mcp-action="restart" data-mcp-name="${name}">${icon('refresh')}Restart</button>` : ''}
                    ${managed.builtin ? '' : `<button type="button" class="ghost-btn" data-mcp-busy data-mcp-action="remove" data-mcp-name="${name}">${icon('trash')}Remove</button>`}
                </div>
            `);
        });
        this.setBusy(Boolean(this.busy));
    }
}

const mcpManager = new McpManager();
