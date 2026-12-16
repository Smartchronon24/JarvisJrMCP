/* filepath: c:\Navaneth\Study\JarvisMCP\frontend\src\js\activity.js */
/**
 * Activity Screen & Tool Execution Display
 * Shows MCP tool calls, results, and execution logs
 */

class ActivityScreen {
    constructor() {
        this.activityList = document.getElementById('activity-list');
        this.filterButtons = document.querySelectorAll('.filter-btn');
        this.mcpSelect = document.getElementById('mcp-select');
        this.currentFilter = 'all';
        this.currentMcpFilter = '';

        this.setupEventListeners();
        this.renderActivity();
        this.renderMcpOptions();

        appState.on('mcp_status_changed', () => this.renderMcpOptions());
        appState.on('tool_call_started', () => this.renderActivity());
        appState.on('tool_call_completed', () => this.renderActivity());
        appState.on('tool_call_failed', () => this.renderActivity());
        appState.on('plan_created', () => this.renderActivity());
    }

    setupEventListeners() {
        this.filterButtons.forEach((btn) => {
            btn.addEventListener('click', () => {
                this.filterButtons.forEach((b) => b.classList.remove('active'));
                btn.classList.add('active');
                this.currentFilter = btn.dataset.filter;
                this.renderActivity();
            });
        });

        this.mcpSelect.addEventListener('change', (e) => {
            this.currentMcpFilter = e.target.value;
            this.renderActivity();
        });
    }

    /** The filter lists whatever is installed now. */
    renderMcpOptions() {
        const servers = appState.mcpServers;
        this.mcpSelect.replaceChildren(
            new Option('All MCPs', ''),
            ...servers.map((server) => new Option(server.name || server.id, server.id)),
        );
        if (servers.some((server) => server.id === this.currentMcpFilter)) {
            this.mcpSelect.value = this.currentMcpFilter;
        } else if (this.currentMcpFilter) {
            this.currentMcpFilter = '';
            this.renderActivity();
        }
    }

    renderActivity() {
        const executions = appState.getToolExecutions(this.currentFilter, this.currentMcpFilter);
        const plans = appState.getWorkerPlans();

        if (executions.length === 0 && plans.length === 0) {
            this.activityList.innerHTML = `
                <div class="activity-empty">
                    <strong>Nothing here yet</strong>
                    Tool calls Jarvis makes in this session will show up here.
                </div>
            `;
            return;
        }

        this.activityList.innerHTML = plans.map((plan) => this.createPlanCard(plan)).join('')
            + executions.map((exec) => this.createToolCard(exec)).join('');

        this.setupToolCardListeners();
    }

    createToolCard(execution) {
        const statusClass = execution.status;
        const statusLabel = execution.status.charAt(0).toUpperCase() + execution.status.slice(1);
        const durationMs = execution.duration;
        const durationSec = (durationMs / 1000).toFixed(2);
        const argsJson = JSON.stringify(execution.arguments, null, 2);
        const resultJson = typeof execution.result === 'string' 
            ? execution.result 
            : JSON.stringify(execution.result, null, 2);

        const serverName = appState.mcpServers.find((srv) => srv.id === execution.mcpServer)?.name || execution.mcpServer;
        const toolName = String(execution.tool || '').replace(/[_-]+/g, ' ');
        const duration = execution.status === 'running' ? '' : `${durationSec}s`;

        return `
            <div class="tool-card" data-exec-id="${this.escapeHtml(String(execution.id))}">
                <div class="tool-card-header" role="button" tabindex="0" aria-expanded="false">
                    <span class="tool-card-icon">${serverIcon(execution.mcpServer)}</span>
                    <div class="tool-info">
                        <strong>${this.escapeHtml(toolName.charAt(0).toUpperCase() + toolName.slice(1))}</strong>
                        <span>${this.escapeHtml(serverName)} · <code>${this.escapeHtml(execution.tool || '')}</code></span>
                    </div>
                    <div class="tool-meta">
                        <span class="tool-status ${statusClass}">
                            <span class="status-dot ${statusClass}"></span>${statusLabel}
                        </span>
                        <span class="tool-duration">${duration}</span>
                        <span class="tool-expand-btn">${icon('chevron')}</span>
                    </div>
                </div>
                <div class="tool-card-content">
                    <div class="tool-section">
                        <div class="tool-section-title">Arguments</div>
                        <div class="tool-args">${this.escapeHtml(argsJson)}</div>
                    </div>
                    <div class="tool-section">
                        <div class="tool-section-title">Result</div>
                        <div class="tool-result">${this.escapeHtml(resultJson || '—')}</div>
                    </div>
                </div>
            </div>
        `;
    }

    createPlanCard(plan) {
        const steps = plan.steps.map((step, index) => `
            <li><span>${index + 1}.</span> ${this.escapeHtml(step)}</li>
        `).join('');
        return `
            <div class="worker-plan-card">
                <div class="worker-plan-header">
                    <strong>Worker plan</strong>
                    <span>Planning</span>
                </div>
                <ol>${steps}</ol>
            </div>
        `;
    }

    setupToolCardListeners() {
        this.activityList.querySelectorAll('.tool-card-header').forEach((header) => {
            const toggle = () => {
                const card = header.closest('.tool-card');
                card.classList.toggle('expanded');
                header.setAttribute('aria-expanded', card.classList.contains('expanded'));
            };
            header.addEventListener('click', toggle);
            header.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggle();
                }
            });
        });
    }

    escapeHtml(text) {
        const map = {
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            '"': '&quot;',
            "'": '&#039;',
        };
        return String(text ?? '').replace(/[&<>"']/g, (m) => map[m]);
    }
}

const activityScreen = new ActivityScreen();