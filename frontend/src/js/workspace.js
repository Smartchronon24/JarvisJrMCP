/**
 * Workspace folder picker.
 *
 * The workspace is the folder Jarvis's tools may use without extra checks;
 * anything outside it asks for approval, even in Auto mode. It is shown on a
 * chip in the chat header (which opens a popover) and on the Settings page.
 * Both show the same form and stay in step.
 */

class WorkspacePicker {
    constructor() {
        this.info = null;
        this.busy = false;
        this.chip = document.getElementById('workspace-btn');
        this.chipName = document.getElementById('workspace-chip-name');
        this.popover = document.getElementById('workspace-popover');
        this.forms = [...document.querySelectorAll('[data-workspace-form]')];
        if (!this.chip || !this.popover) return;

        this.forms.forEach((host) => this._buildForm(host));
        this.chip.addEventListener('click', () => this.toggle());
        document.addEventListener('mousedown', (e) => {
            if (!this.popover.hidden && !this.popover.contains(e.target) && !this.chip.contains(e.target)) {
                this.close(false);
            }
        });
        this.popover.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                this.close(true);
            }
        });
        appState.on('streaming_changed', () => this._render());
        this.load();
    }

    async load() {
        try {
            const res = await fetch('/api/workspace');
            if (res.ok) this.info = await res.json();
        } catch {
            /* offline: keep the placeholder */
        }
        this._render();
    }

    // ------------------------------------------------------------------
    // Popover
    // ------------------------------------------------------------------

    toggle() {
        if (this.popover.hidden) this.open();
        else this.close(true);
    }

    open() {
        this.popover.hidden = false;
        this.chip.setAttribute('aria-expanded', 'true');
        this.load();
        const input = this.popover.querySelector('.workspace-input');
        input?.focus({ preventScroll: true });
        input?.select();
    }

    close(returnFocus) {
        if (this.popover.hidden) return;
        this.popover.hidden = true;
        this.chip.setAttribute('aria-expanded', 'false');
        if (returnFocus) this.chip.focus({ preventScroll: true });
    }

    // ------------------------------------------------------------------
    // Form
    // ------------------------------------------------------------------

    _buildForm(host) {
        const id = `workspace-input-${host.dataset.workspaceForm}`;
        host.innerHTML = `
            <div class="workspace-form">
                <p class="workspace-note">
                    Jarvis can read and write files and run terminal commands in this folder.
                    Anything outside it asks for your approval first, even in Auto mode.
                </p>
                <div class="workspace-current">
                    <span class="workspace-current-icon">${icon('folder')}</span>
                    <div class="workspace-current-text">
                        <span class="workspace-current-name">Loading…</span>
                        <code class="workspace-current-path"></code>
                    </div>
                </div>
                <p class="workspace-warning" hidden></p>
                <form class="workspace-change" novalidate>
                    <label class="visually-hidden" for="${id}">Folder path</label>
                    <input id="${id}" class="input-field workspace-input" type="text" spellcheck="false"
                           autocomplete="off" placeholder="Paste a folder path, e.g. C:\\Users\\you\\Projects">
                    <div class="workspace-actions">
                        <button type="button" class="ghost-btn workspace-browse">
                            ${icon('folder')}<span>Browse…</span>
                        </button>
                        <button type="submit" class="settings-save-btn workspace-use">Use this folder</button>
                    </div>
                </form>
                <div class="workspace-recent" hidden>
                    <span class="workspace-recent-label">Recent</span>
                    <div class="workspace-recent-list"></div>
                </div>
                <p class="workspace-message" role="status" aria-live="polite"></p>
            </div>
        `;
        const form = host.querySelector('.workspace-change');
        form.addEventListener('submit', (e) => {
            e.preventDefault();
            this.apply(form.querySelector('.workspace-input').value, host);
        });
        host.querySelector('.workspace-browse').addEventListener('click', () => this.browse(host));
        host.querySelector('.workspace-recent-list').addEventListener('click', (e) => {
            const item = e.target.closest('[data-path]');
            if (item) this.apply(item.dataset.path, host);
        });
    }

    _render() {
        const info = this.info;
        const streaming = Boolean(appState.isStreaming);
        if (info) {
            this.chipName.textContent = info.name;
            this.chip.title = info.exists
                ? `Workspace: ${info.path}`
                : `Workspace folder not found: ${info.path}`;
            this.chip.classList.toggle('missing', !info.exists);
        }
        this.forms.forEach((host) => {
            if (info) {
                host.querySelector('.workspace-current-name').textContent = info.name;
                host.querySelector('.workspace-current-path').textContent = info.path;
                const warning = host.querySelector('.workspace-warning');
                const protectedNames = (info.protected || []).map((p) => this._name(p));
                if (!info.exists) {
                    warning.textContent = 'This folder no longer exists, so Jarvis cannot use any files. Choose another folder.';
                } else if (protectedNames.length) {
                    warning.textContent = `This folder holds Jarvis's own keys and data (${protectedNames.join(', ')}). ` +
                        'Those still ask for your approval every time.';
                }
                warning.hidden = info.exists && !protectedNames.length;
                warning.dataset.tone = info.exists ? 'info' : 'error';
                const input = host.querySelector('.workspace-input');
                if (document.activeElement !== input && !input.dataset.edited) input.value = info.path;

                const choices = [...(info.recent || [])];
                if (info.default && !this._samePath(info.default, info.path) &&
                    !choices.some((p) => this._samePath(p, info.default))) {
                    choices.push(info.default);
                }
                const recent = host.querySelector('.workspace-recent');
                recent.hidden = choices.length === 0;
                host.querySelector('.workspace-recent-list').innerHTML = choices.map((p) => `
                    <button type="button" class="workspace-recent-item" data-path="${this._esc(p)}" title="${this._esc(p)}">
                        ${icon('folder')}
                        <span class="workspace-recent-name">${this._esc(this._name(p))}${
                            this._samePath(p, info.default) ? ' <span class="workspace-default-tag">default</span>' : ''}</span>
                        <span class="workspace-recent-path">${this._esc(p)}</span>
                    </button>`).join('');
            }
            host.querySelectorAll('button').forEach((b) => { b.disabled = this.busy || streaming; });
            if (streaming && !this.busy) {
                this._message(host, 'Jarvis is working on a request. You can change the folder when it finishes.', 'info');
            } else if (!streaming && host.dataset.streamNote) {
                this._message(host, '');
            }
            host.dataset.streamNote = streaming ? '1' : '';
        });
    }

    async browse(host) {
        if (this.busy) return;
        this.busy = true;
        this._render();
        this._message(host, 'Choose a folder in the window that opened…', 'info');
        try {
            const res = await fetch('/api/workspace/browse', { method: 'POST' });
            const data = await res.json().catch(() => ({}));
            this.busy = false;
            if (!res.ok) {
                this._message(host, data.error || 'Could not open a folder picker. Paste the path instead.', 'error');
            } else if (data.cancelled) {
                this._message(host, '');
            } else if (data.path) {
                await this.apply(data.path, host);
                return;
            }
        } catch {
            this.busy = false;
            this._message(host, 'Could not reach Jarvis.', 'error');
        }
        this._render();
    }

    async apply(path, host) {
        path = String(path || '').trim();
        if (this.busy || appState.isStreaming) return;
        if (!path) {
            this._message(host, 'Enter a folder path.', 'error');
            return;
        }
        if (this.info && this._samePath(path.replace(/^"|"$/g, ''), this.info.path)) {
            this._message(host, 'That is already the workspace.', 'info');
            return;
        }
        this.busy = true;
        this._render();
        this._message(host, 'Switching…', 'info');
        try {
            const res = await fetch('/api/workspace', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                this._message(host, data.error || 'Could not change the folder.', 'error');
            } else {
                this.info = data;
                this.forms.forEach((h) => {
                    const input = h.querySelector('.workspace-input');
                    delete input.dataset.edited;
                    input.value = data.path;
                });
                this.forms.forEach((h) => this._message(h, ''));
                if (data.terminal === 'busy') {
                    this._message(host, `Jarvis now works in ${data.name}. The terminal is still running a ` +
                        'program, so it stays in the old folder until that finishes or Jarvis restarts.', 'info');
                } else {
                    this._message(host, `Jarvis now works in ${data.name}.`, 'success');
                }
            }
        } catch {
            this._message(host, 'Could not reach Jarvis.', 'error');
        } finally {
            this.busy = false;
            this._render();
        }
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------

    _message(host, text, tone = '') {
        const el = host.querySelector('.workspace-message');
        el.textContent = text;
        el.dataset.tone = tone;
    }

    _samePath(a, b) {
        const norm = (p) => String(p || '').replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase();
        return norm(a) === norm(b);
    }

    _name(path) {
        const parts = String(path).split(/[\\/]+/).filter(Boolean);
        return parts[parts.length - 1] || path;
    }

    _esc(value) {
        const div = document.createElement('div');
        div.textContent = value == null ? '' : String(value);
        return div.innerHTML.replace(/"/g, '&quot;');
    }
}

document.addEventListener('DOMContentLoaded', () => {
    window.workspacePicker = new WorkspacePicker();
    // Typing in a form stops a later refresh from overwriting what was typed.
    document.querySelectorAll('.workspace-input').forEach((input) => {
        input.addEventListener('input', () => { input.dataset.edited = '1'; });
    });
});
