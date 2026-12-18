/* Usage and bookkeeping dashboard */

class UsageScreen {
    constructor() {
        this.providerGrid = document.getElementById('provider-grid');
        this.llmGrid = document.getElementById('llm-grid');
        this.recentList = document.getElementById('recent-activity-list');
        this.status = document.getElementById('usage-status');
        this.refreshButton = document.getElementById('usage-refresh-btn');
        this.detail = document.getElementById('usage-detail');
        this.toolFilters = document.getElementById('tool-call-filters');
        this.toolList = document.getElementById('tool-call-list');
        this.toolFilter = '';
        this.providers = [];
        this.hasLoaded = false;

        this.refreshButton.addEventListener('click', () => this.load(true));
        this.toolFilters.addEventListener('click', (event) => {
            const button = event.target.closest('[data-outcome]');
            if (!button) return;
            this.toolFilter = button.dataset.outcome;
            this.loadToolCalls();
        });
        // Calls made since the last visit should be there without pressing Refresh.
        appState.on('page_changed', (page) => {
            if (page === 'usage' && this.hasLoaded) this.load();
        });
        this.providerGrid.addEventListener('click', (event) => {
            const card = event.target.closest('[data-provider]');
            if (card) this.showProviderDetail(card.dataset.provider);
        });
        this.load();
    }

    async load(manual = false) {
        this.setLoading(manual);
        const [providersResult, llmResult] = await Promise.allSettled([
            this.fetchJson('/api/usage/providers'),
            this.fetchJson('/api/usage/llm'),
        ]);

        const providerError = providersResult.status === 'rejected';
        const llmError = llmResult.status === 'rejected';

        if (providerError) {
            this.providerGrid.innerHTML = this.errorState('Provider usage is unavailable.');
        } else {
            this.providers = Array.isArray(providersResult.value) ? providersResult.value : [];
            this.renderProviders();
        }

        if (llmError) {
            this.llmGrid.innerHTML = this.errorState('LLM usage is unavailable.');
        } else {
            this.renderLlm(Array.isArray(llmResult.value) ? llmResult.value : []);
        }

        await Promise.all([this.loadRecentActivity(), this.loadToolCalls()]);
        this.hasLoaded = true;
        this.refreshButton.disabled = false;
        this.status.textContent = providerError || llmError
            ? 'Some usage data could not be loaded.'
            : 'Usage data updated';
        this.status.className = `usage-status ${providerError || llmError ? 'error' : 'success'}`;
        window.setTimeout(() => {
            if (this.status.classList.contains('success')) this.status.textContent = '';
        }, 2500);
    }

    async loadRecentActivity() {
        const providerPromises = this.providers.map((provider) =>
            this.fetchJson(`/api/usage/providers/${encodeURIComponent(provider.provider)}/recent?limit=10`)
                .then((items) => (Array.isArray(items) ? items : []))
                .catch(() => [])
        );
        const [providerItems, llmItems] = await Promise.all([
            Promise.all(providerPromises),
            this.fetchJson('/api/usage/llm/recent?limit=10').catch(() => []),
        ]);
        const providerActivity = providerItems.flat();
        const llmActivity = Array.isArray(llmItems) ? llmItems : [];
        const activity = providerActivity.map((item) => ({ ...item, kind: 'provider' }))
            .concat(llmActivity.map((item) => ({ ...item, kind: 'llm' })))
            .sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp))
            .slice(0, 10);
        this.recentList.innerHTML = activity.length
            ? activity.map((item) => this.activityRow(item)).join('')
            : '<div class="usage-empty">No recorded activity yet.</div>';
    }

    // ---------------------------------------------------------------------
    // Tool calls: everything the model asked to run, and what became of it
    // ---------------------------------------------------------------------

    async loadToolCalls() {
        const query = this.toolFilter ? `?outcome=${encodeURIComponent(this.toolFilter)}&limit=50` : '?limit=50';
        const [summary, calls] = await Promise.all([
            this.fetchJson('/api/usage/tools/summary').catch(() => null),
            this.fetchJson(`/api/usage/tools${query}`).catch(() => null),
        ]);
        this.renderToolFilters(summary?.totals);
        if (!Array.isArray(calls)) {
            this.toolList.innerHTML = this.errorState('Tool calls are unavailable.');
            return;
        }
        this.toolList.innerHTML = calls.length
            ? calls.map((call) => this.toolCallRow(call)).join('')
            : `<div class="usage-empty">${this.toolFilter ? `No ${this.toolFilter} tool calls.` : 'No tool calls recorded yet.'}</div>`;
    }

    renderToolFilters(totals = {}) {
        const all = Object.values(totals || {}).reduce((sum, n) => sum + (Number(n) || 0), 0);
        const options = [['', 'All', all], ...['succeeded', 'rejected', 'failed', 'blocked']
            .map((outcome) => [outcome, this.outcomeLabel(outcome), Number(totals?.[outcome]) || 0])];
        this.toolFilters.innerHTML = options.map(([value, label, count]) => `
            <button type="button" class="tool-call-filter ${value}" data-outcome="${value}"
                aria-pressed="${this.toolFilter === value}">${label} <span>${this.formatNumber(count)}</span></button>
        `).join('');
    }

    toolCallRow(call) {
        const outcome = this.escape(call.outcome);
        const harness = call.agent === 'external_harness';
        const approval = (harness && { auto: 'Read-only', denied: 'Not allowed' }[call.approval]) || {
            auto: 'Auto mode', approved: 'Approved by you', denied: 'Denied by you', allowed: 'Always allowed',
            timed_out: 'Not answered in time', cancelled: 'Stopped before it ran',
        }[call.approval] || (call.outcome === 'blocked' ? 'Never offered' : '');
        const problem = {
            not_allowed: 'Asked for a tool it was not given', invalid_arguments: 'Bad arguments',
            crashed: 'Tool crashed', interrupted: 'Interrupted mid-run', tool_error: 'Tool reported an error',
            mcp_execution_error: 'MCP call failed', unknown_tool: 'Unknown tool', unavailable: 'Server unavailable',
            disabled: 'Tool switched off', not_approved: 'Not approved', unavailable_tool: 'Switched off or not connected', server_not_connected: 'Server not connected', authorization_denied: 'Not authorized',
        }[call.error_type] || call.error_type || '';
        const facts = [
            call.agent && ['Called by', harness ? 'A harness, through JarvisMCP' : `Jarvis (${call.agent})`],
            approval && ['Approval', approval],
            problem && ['Problem', problem],
            call.wait_ms != null && ['Waited for you', this.formatDuration(call.wait_ms)],
            call.duration_ms != null && ['Ran for', this.formatDuration(call.duration_ms)],
            call.result_chars != null && ['Result size', `${this.formatNumber(call.result_chars)} characters`],
        ].filter(Boolean);
        return `
            <details class="tool-call-row">
                <summary>
                    <span class="tool-call-time">${this.formatDateTime(call.timestamp)}</span>
                    <span class="tool-call-name"><span class="tool-call-server">${harness ? 'harness · ' : ''}${this.escape(call.server || '?')}</span><code>${this.escape(call.tool)}</code></span>
                    <span class="tool-call-approval">${this.escape(approval)}</span>
                    <span class="tool-call-outcome ${outcome}">${this.escape(this.outcomeLabel(call.outcome))}</span>
                </summary>
                <div class="tool-call-body">
                    <dl>${facts.map(([key, value]) => `<div><dt>${key}</dt><dd>${this.escape(value)}</dd></div>`).join('')}</dl>
                    <h4>Arguments</h4>
                    <pre>${this.escape(this.prettyJson(call.arguments) || 'None')}</pre>
                    ${call.detail ? `<h4>${call.outcome === 'succeeded' ? 'Result' : 'What happened'}</h4><pre>${this.escape(call.detail)}</pre>` : ''}
                </div>
            </details>
        `;
    }

    outcomeLabel(outcome) {
        return { succeeded: 'Succeeded', rejected: 'Rejected', failed: 'Failed', blocked: 'Blocked' }[outcome] || outcome;
    }

    prettyJson(text) {
        if (!text) return '';
        try { return JSON.stringify(JSON.parse(text), null, 2); } catch (e) { return text; }
    }

    formatDuration(ms) {
        const value = Number(ms) || 0;
        return value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(value < 10000 ? 1 : 0)} s`;
    }

    formatDateTime(value) {
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return 'Unknown time';
        const sameDay = date.toDateString() === new Date().toDateString();
        return sameDay
            ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
            : date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    }

    async showProviderDetail(providerName) {
        const provider = this.providers.find((item) => item.provider === providerName);
        if (!provider) return;
        this.detail.hidden = false;
        this.detail.innerHTML = '<div class="usage-loading">Loading provider details...</div>';
        const recent = await this.fetchJson(`/api/usage/providers/${encodeURIComponent(providerName)}/recent?limit=20`).catch(() => []);
        this.detail.innerHTML = this.providerDetail(provider, Array.isArray(recent) ? recent : []);
        this.detail.querySelector('.usage-detail-close').addEventListener('click', () => {
            this.detail.hidden = true;
        });
        this.detail.querySelector('form').addEventListener('submit', (event) => {
            event.preventDefault();
            this.saveQuota(providerName, event.currentTarget);
        });
    }

    async saveQuota(providerName, form) {
        const button = form.querySelector('button');
        button.disabled = true;
        const payload = {
            quota_limit: Number(form.elements.quota_limit.value),
            period_start: form.elements.period_start.value,
            baseline_used: Number(form.elements.baseline_used.value),
        };
        try {
            const updated = await this.fetchJson(`/api/usage/providers/${encodeURIComponent(providerName)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const index = this.providers.findIndex((item) => item.provider === providerName);
            if (index >= 0) this.providers[index] = updated;
            this.renderProviders();
            this.showProviderDetail(providerName);
            this.status.textContent = `${this.displayName(providerName)} quota saved`;
            this.status.className = 'usage-status success';
        } catch (error) {
            this.status.textContent = error.message || 'Unable to save quota';
            this.status.className = 'usage-status error';
            button.disabled = false;
        }
    }

    renderProviders() {
        if (!this.providers.length) {
            this.providerGrid.innerHTML = '<div class="usage-empty">No provider usage has been recorded yet.</div>';
            return;
        }
        this.providerGrid.innerHTML = this.providers.map((provider) => {
            const percentage = Math.min(100, Math.max(0, Number(provider.percentage_used) || 0));
            const state = percentage >= 90 ? 'critical' : percentage >= 70 ? 'warning' : 'normal';
            return `
                <button class="provider-card ${state}" type="button" data-provider="${this.escape(provider.provider)}">
                    <span class="provider-card-top"><span>${this.escape(this.displayName(provider.provider))}</span><span class="provider-action">Configure ↗</span></span>
                    <strong>${this.formatNumber(provider.used)} <small>/ ${this.formatNumber(provider.quota_limit)}</small></strong>
                    <span class="provider-percent">${percentage.toFixed(1)}% used</span>
                    <span class="usage-progress"><span style="width:${percentage}%"></span></span>
                    <span class="provider-period">${this.escape(this.periodLabel(provider.period_start))} · ${this.formatNumber(provider.remaining)} remaining</span>
                </button>
            `;
        }).join('');
    }

    renderLlm(rows) {
        const byRole = { router: [], worker: [], fallback: [] };
        rows.forEach((row) => {
            if (byRole[row.role]) byRole[row.role].push(row);
        });
        this.llmGrid.innerHTML = ['router', 'worker'].map((role) => {
            const roleRows = byRole[role];
            const requests = roleRows.reduce((total, row) => total + (Number(row.request_count) || 0), 0);
            const tokens = roleRows.reduce((total, row) => total + (Number(row.total_tokens) || 0), 0);
            const models = roleRows.map((row) => row.model).filter(Boolean);
            return `
                <article class="llm-card ${role}">
                    <div class="llm-card-heading"><span class="role-mark">${role === 'router' ? 'R' : 'W'}</span><div><p>${role}</p><span>${role === 'router' ? 'Fast-path decisions' : 'Delegated execution'}</span></div></div>
                    <strong>${this.formatNumber(requests)} <small>invocations</small></strong>
                    <dl><div><dt>Models</dt><dd>${this.escape(models.length ? models.join(', ') : 'Unavailable')}</dd></div><div><dt>Tokens</dt><dd>${tokens ? this.formatNumber(tokens) : 'Unavailable'}</dd></div></dl>
                </article>
            `;
        }).join('');
    }

    activityRow(item) {
        const source = item.kind === 'provider' ? this.displayName(item.provider) : this.displayName(item.role);
        const detail = item.kind === 'provider' ? item.operation : item.model;
        const success = item.success === 1 || item.success === true;
        return `<div class="recent-activity-row"><span class="activity-source ${item.kind}">${this.escape(source)}</span><strong>${this.escape(detail || 'Invocation')}</strong><span>${this.formatTime(item.timestamp)}</span><span class="activity-result ${success ? 'ok' : 'failed'}">${success ? 'OK' : 'Failed'}</span></div>`;
    }

    providerDetail(provider, recent) {
        return `<div class="usage-detail-header"><div><p class="usage-kicker">Provider details</p><h2>${this.escape(this.displayName(provider.provider))}</h2></div><button class="usage-detail-close" type="button" title="Close details">×</button></div>
            <div class="detail-stats"><div><span>Used</span><strong>${this.formatNumber(provider.used)} / ${this.formatNumber(provider.quota_limit)}</strong></div><div><span>Remaining</span><strong>${this.formatNumber(provider.remaining)}</strong></div><div><span>Period start</span><strong>${this.escape(provider.period_start || 'Unavailable')}</strong></div></div>
            <form class="quota-form"><label>Quota limit<input name="quota_limit" type="number" min="0" required value="${Number(provider.quota_limit) || 0}"></label><label>Starting usage<input name="baseline_used" type="number" min="0" required value="${Number(provider.baseline_used) || 0}"></label><label>Period start<input name="period_start" type="date" required value="${this.escape(provider.period_start || '')}"></label><button type="submit">Save quota</button></form>
            <div class="detail-activity"><h3>Recent operations</h3>${recent.length ? recent.map((item) => this.activityRow({ ...item, kind: 'provider' })).join('') : '<div class="usage-empty">No recent operations.</div>'}</div>`;
    }

    setLoading(manual) {
        this.refreshButton.disabled = true;
        this.status.textContent = manual ? 'Refreshing usage...' : 'Loading usage...';
        this.status.className = 'usage-status loading';
        if (!this.hasLoaded) {
            this.providerGrid.innerHTML = '<div class="usage-loading">Loading provider usage...</div>';
            this.llmGrid.innerHTML = '<div class="usage-loading">Loading model usage...</div>';
            this.recentList.innerHTML = '<div class="usage-loading">Loading recent activity...</div>';
        }
    }

    async fetchJson(url, options = {}) {
        const response = await fetch(url, options);
        if (!response.ok) throw new Error(`Request failed (${response.status})`);
        return response.json();
    }

    displayName(value) { return String(value || 'Unknown').replace(/^./, (char) => char.toUpperCase()); }
    formatNumber(value) { return Number(value || 0).toLocaleString(); }
    formatTime(value) { const date = new Date(value); return Number.isNaN(date.getTime()) ? 'Unknown time' : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }); }
    periodLabel(value) { return value ? `Since ${value}` : 'Period unavailable'; }
    escape(value) { return String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' }[char])); }
    errorState(message) { return `<div class="usage-error">${this.escape(message)}</div>`; }
}

const usageScreen = new UsageScreen();
