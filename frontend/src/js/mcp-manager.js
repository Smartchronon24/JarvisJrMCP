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
    connecting: () => 'Connecting and reading its tools. A first download can take a minute.',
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

function mcpLines(text) {
    return text.split('\n').map((line) => line.trim()).filter(Boolean);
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
                    <p class="mcp-hint">An MCP server is a program that runs on this computer as you. Add only ones you trust. Windows will ask you to confirm.</p>

                    <details class="mcp-paste">
                        <summary>Paste the JSON config from the server's README</summary>
                        <textarea class="input-field" id="mcp-paste" rows="5" spellcheck="false"
                            placeholder='{"mcpServers": {"github": {"command": "npx", "args": ["-y", "..."]}}}'></textarea>
                        <button type="button" class="ghost-btn mcp-fill-btn">Fill in the form</button>
                    </details>

                    <label for="mcp-name">Name</label>
                    <input class="input-field" id="mcp-name" name="name" maxlength="24" placeholder="github">

                    <label for="mcp-description">What is it for?</label>
                    <input class="input-field" id="mcp-description" name="description" maxlength="300"
                        placeholder="GitHub repositories, issues and pull requests">
                    <p class="mcp-hint">The Router reads this to decide when to use the server, so name the subjects it covers.</p>

                    <label for="mcp-command">Command</label>
                    <input class="input-field" id="mcp-command" name="command" spellcheck="false"
                        placeholder="npx, uvx, or a full path to a program">

                    <label for="mcp-args">Arguments, one per line, without quotes</label>
                    <textarea class="input-field" id="mcp-args" name="args" rows="3" spellcheck="false"></textarea>

                    <label for="mcp-env">Settings and keys, one NAME=value per line (optional)</label>
                    <textarea class="input-field" id="mcp-env" name="env" rows="2" spellcheck="false"></textarea>
                    <p class="mcp-hint">Saved unencrypted in data/mcp_servers.json, which git ignores. It gets none of Jarvis's own keys.</p>

                    <label for="mcp-cwd">Working folder, full path (optional)</label>
                    <input class="input-field" id="mcp-cwd" name="cwd" spellcheck="false">

                    <label class="mcp-check">
                        <input type="checkbox" name="coding_agents">
                        <span>Share with coding agents (Claude, Codex, Copilot). They get its read-only tools and will not ask you before each call.</span>
                    </label>

                    <p class="mcp-form-message" role="status"></p>
                    <div class="mcp-form-actions">
                        <button type="button" class="ghost-btn mcp-close-btn">Close</button>
                        <button type="submit" class="settings-save-btn" data-mcp-busy>Add MCP</button>
                    </div>
                </form>
            </dialog>
        `);
        this.dialog = document.body.querySelector('.mcp-dialog');
        this.form = this.dialog.querySelector('form');
        this.message = this.dialog.querySelector('.mcp-form-message');
        this.dialog.querySelector('.mcp-close-btn').addEventListener('click', () => this.dialog.close());
        this.dialog.querySelector('.mcp-fill-btn').addEventListener('click', () => this.fillFromPaste());
        this.form.addEventListener('submit', (event) => {
            event.preventDefault();
            this.submit();
        });
    }

    openDialog() {
        this.say('');
        this.dialog.showModal();
        this.form.elements.namedItem('name').focus();
    }

    say(text, failed = false) {
        this.message.textContent = text;
        this.message.classList.toggle('error', failed);
    }

    fillFromPaste() {
        try {
            const pasted = JSON.parse(this.dialog.querySelector('#mcp-paste').value);
            let name = '';
            let config = pasted;
            if (!pasted.command) {
                const entries = Object.entries(pasted.mcpServers || pasted.servers || pasted);
                if (entries.length !== 1) throw new Error('paste one server at a time');
                [[name, config]] = entries;
            }
            if (config?.url) throw new Error('only servers started by a command are supported, not URLs');
            if (!config?.command) throw new Error('there is no "command" in it');

            const set = (field, value) => { this.form.elements.namedItem(field).value = value; };
            if (name) set('name', name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 24));
            set('command', config.command);
            set('args', (config.args || []).join('\n'));
            set('env', Object.entries(config.env || {}).map(([key, value]) => `${key}=${value}`).join('\n'));
            set('cwd', config.cwd || '');
            if (config.description) set('description', config.description);
            this.say('Filled in. Replace any placeholder keys, and say what it is for.');
        } catch (error) {
            this.say(`Could not use that JSON: ${error.message}.`, true);
        }
    }

    readForm() {
        const value = (field) => this.form.elements.namedItem(field).value.trim();
        const env = {};
        for (const line of mcpLines(value('env'))) {
            const split = line.indexOf('=');
            // The line itself may be a key, so it is not repeated in the message.
            if (split < 1) throw new Error('Each settings line must look like NAME=value.');
            env[line.slice(0, split).trim()] = line.slice(split + 1).trim();
        }
        return {
            name: value('name'),
            config: {
                command: value('command'),
                args: mcpLines(value('args')),
                env,
                cwd: value('cwd'),
                description: value('description'),
                coding_agents: this.form.elements.namedItem('coding_agents').checked,
            },
        };
    }

    async submit() {
        try {
            const body = this.readForm();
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
            this.dialog.querySelector('#mcp-paste').value = '';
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
            const restartable = managed.status === 'connected' || managed.status === 'failed';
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
