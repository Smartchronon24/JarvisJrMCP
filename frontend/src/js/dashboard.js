/**
 * The JarvisMCP dashboard: this website without the chat (python main.py --dashboard).
 *
 * Only that server adds this file to the page. It puts a switch on each tool card,
 * and keeps tool calls and server states fresh while harnesses work.
 */

const DASHBOARD_REFRESH_MS = 4000;

class HarnessDashboard {
    constructor() {
        this.saving = new Set();
        document.title = 'JarvisMCP Dashboard';
        document.querySelector('.logo-text').textContent = 'JarvisMCP';
        document.querySelector('#page-tools .page-header p').textContent = 'What your harnesses can use';
        document.querySelector('#page-usage .page-header p').textContent = 'What your harnesses called through JarvisMCP, and what it used.';
        document.querySelector('#page-settings .page-header p').textContent = 'How this page looks';

        this.grid = document.getElementById('tools-grid');
        this.notice = document.createElement('p');
        this.notice.className = 'dashboard-notice';
        this.notice.setAttribute('role', 'status');
        this.grid.before(this.notice);

        this.grid.addEventListener('click', (event) => {
            const button = event.target.closest('[data-harness-switch]');
            if (button) this.setEnabled(button.dataset.harnessSwitch, button.getAttribute('aria-checked') !== 'true');
        });
        // Registered after the Tools screen and the manager, so the cards and their buttons exist.
        appState.on('mcp_status_changed', () => this.decorate());
        appState.on('mcp_toggled', () => this.decorate());
        this.decorate();

        this.timer = setInterval(() => this.refresh(), DASHBOARD_REFRESH_MS);
        document.addEventListener('DOMContentLoaded', () => {
            document.querySelector('.nav-item[data-page="tools"]').click();
        });
    }

    async refresh() {
        if (document.hidden) return;
        const page = appState.getCurrentPage();
        if (page === 'usage') {
            // Redrawing would close a call that is open for reading.
            if (!usageScreen.toolList.querySelector('details[open]')) usageScreen.loadToolCalls();
        } else if (page === 'tools' && !this.saving.size) {
            await appState.refreshMcpStatus();
        }
    }

    decorate() {
        const info = appState.switches;
        if (info) {
            this.notice.classList.toggle('error', Boolean(info.error || this.failure));
            this.notice.textContent = this.failure || info.error || (info.exists
                ? 'Switches apply to open harness sessions within seconds.'
                : 'No switches are saved yet, so every server is on for harnesses.');
            this.notice.title = info.file;
        }
        this.grid.querySelectorAll('[data-server-id]').forEach((card) => {
            const id = card.dataset.serverId;
            if (!(id in (appState.policy || {})) || card.querySelector('[data-harness-switch]')) return;
            const on = appState.isMcpEnabled(id);
            const button = document.createElement('button');
            button.type = 'button';
            button.className = `toggle-switch dashboard-switch${on ? ' active' : ''}`;
            button.setAttribute('role', 'switch');
            button.setAttribute('aria-checked', String(on));
            button.setAttribute('aria-label', `${id} for harnesses`);
            button.dataset.harnessSwitch = id;
            button.disabled = this.saving.has(id);
            card.querySelector('.tool-overview-header').append(button);
        });
    }

    async setEnabled(id, enabled) {
        if (this.saving.has(id)) return;
        this.saving.add(id);
        this.failure = '';
        try {
            const res = await fetch('/api/settings/mcp', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ server_name: id, enabled }),
            });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(body.error || `The dashboard answered ${res.status}.`);
        } catch (error) {
            this.failure = `${id} was not switched: ${error.message}`;
        }
        this.saving.delete(id);
        await appState.refreshMcpStatus();
        setTimeout(() => this.refresh(), 1500); // it takes a moment to start or stop
    }
}

const harnessDashboard = new HarnessDashboard();
