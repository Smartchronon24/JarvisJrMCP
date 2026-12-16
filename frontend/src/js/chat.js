/* filepath: c:\Navaneth\Study\JarvisMCP\frontend\src\js\chat.js */
/**
 * Chat Interface & Messaging Logic
 * Handles user input, message display, real SSE streaming responses.
 *
 * HARD TASKS (pipeline visibility):
 *  11. Real-time pipeline updates via existing SSE stream — planning_mode passed to backend.
 *  12. Failed/skipped stages correctly rendered with ⚠ / ○ icons.
 *  13. Selected tools reflect actual ToolSnapshot (list(snapshot.tool_names) from backend).
 *  14. Model names obtained dynamically from /api/settings/llm on init.
 *  15. No duplicate backend decision logic in frontend — heuristics live in ollama_agent.py only.
 */

class ChatInterface {
    constructor() {
        this.messageInput = document.getElementById('message-input');
        this.sendBtn = document.getElementById('send-btn');
        this.stopBtn = document.getElementById('stop-btn');
        this.clearChatBtn = document.getElementById('clear-chat-btn');
        this.conversationContainer = document.getElementById('conversation');
        this.composerContainer = document.querySelector('.composer-container');

        // The tool call waiting for the user's answer: { id, node, timer }
        this.approval = null;

        this.setupEventListeners();
        this._setupActivityToggles();
        this.renderConversation();

        appState.on('message_added', () => this.renderConversation());
        appState.on('messages_cleared', () => this.renderConversation());
        appState.on('streaming_changed', () => this.onStreamingStateChanged());

        this.clearChatBtn.addEventListener('click', () => this.clearChat());

        // Stop button
        this.stopBtn.addEventListener('click', async () => {
            try {
                await fetch('/api/chat/cancel', { method: 'POST' });
            } catch (e) {
                console.warn('Cancel request failed:', e);
            }
        });

        // Tool call approval mode (Manual / Auto). The server holds the real value.
        this.approvalModeSelect = document.getElementById('approval-mode-select');
        this.approvalModeSelect?.addEventListener('change', () => this._setApprovalMode(this.approvalModeSelect.value));
        this._loadApprovalMode();

        // Coming back to Home with a card waiting: put focus on it.
        appState.on('page_changed', (page) => {
            if (page === 'home' && this.approval) this.approval.node.focus({ preventScroll: true });
        });

        // Hard 14: Fetch live model config from backend on startup
        this._loadModelInfo();
        window.addEventListener('llm-settings-saved', () => this._loadModelInfo());
        window.addEventListener('mcp-catalog-changed', () => this._loadModelInfo());
    }

    // -------------------------------------------------------------------------
    // Hard 14: Fetch actual model names from backend (no hardcoded strings)
    // -------------------------------------------------------------------------
    async _loadModelInfo() {
        try {
            const [cfgRes, statusRes] = await Promise.all([fetch('/api/settings/llm'), fetch('/api/status')]);
            if (!cfgRes.ok) return;
            const cfg = await cfgRes.json();
            const status = statusRes.ok ? await statusRes.json() : {};
            const el = document.getElementById('header-model-info');
            if (!el) return;

            const problems = [];
            const providers = new Set(
                ['router', 'planner', 'worker', 'selector', 'default'].map((role) => cfg[role]?.provider)
            );
            providers.forEach((provider) => {
                if (cfg.providers?.[provider] && !cfg.providers[provider].configured) {
                    problems.push(`No API key for ${provider}`);
                }
            });
            if (status.error) problems.push(status.error);
            if (status.provider_warning) problems.push(status.provider_warning);
            if (status.tool_search?.mode === 'keyword') problems.push('Semantic tool search is off (is Ollama running?)');

            const search = status.tool_search ? ` · Tool search: ${status.tool_search.mode}` : '';
            el.textContent = `Worker: ${cfg.worker?.model || '—'}${search}`
                + (problems.length ? ` · ⚠ ${problems.join('; ')}` : '');
            el.title = `Router: ${cfg.router?.model} · Planner: ${cfg.planner?.model} · Selector: ${cfg.selector?.model} · Fallback: ${cfg.default?.model}`;
            const dot = el.parentElement?.querySelector('.dot');
            if (dot) dot.style.background = problems.length ? '#f59e0b' : '';
        } catch (e) {
            // Silently fail — server may still be starting
        }
    }

    setupEventListeners() {
        this.sendBtn.addEventListener('click', () => this.sendMessage());

        this.messageInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                this.sendMessage();
            }
        });

        this.messageInput.addEventListener('input', () => {
            this.autoResizeTextarea();
        });

        // Suggestion cards
        document.querySelectorAll('.suggestion-card').forEach((card) => {
            card.addEventListener('click', () => {
                const suggestion = card.dataset.suggestion;
                this.insertSuggestion(suggestion);
            });
        });
    }

    autoResizeTextarea() {
        this.messageInput.style.height = 'auto';
        this.messageInput.style.height = Math.min(this.messageInput.scrollHeight, 200) + 'px';
    }

    async clearChat() {
        if (appState.isStreaming || !window.confirm('Clear this chat history? This cannot be undone.')) {
            return;
        }

        this.clearChatBtn.disabled = true;
        try {
            const response = await fetch('/api/messages', { method: 'DELETE' });
            if (!response.ok) {
                const result = await response.json().catch(() => ({}));
                throw new Error(result.error || `Server returned ${response.status}`);
            }

            appState.clearMessages();
        } catch (error) {
            window.alert(`Could not clear chat history: ${error.message}`);
        } finally {
            this.clearChatBtn.disabled = appState.isStreaming;
        }
    }

    insertSuggestion(suggestion) {
        const suggestions = {
            research: 'Research the latest AI developments',
            compare: 'Compare RTX 4090 vs RTX 5090 specifications',
            files: 'Show me files modified in the last 7 days',
            message: 'Send a WhatsApp message to Alex',
        };
        this.messageInput.value = suggestions[suggestion] || '';
        this.autoResizeTextarea();
        this.messageInput.focus();
    }

    async sendMessage() {
        const content = this.messageInput.value.trim();
        if (!content || appState.isStreaming) {
            return;
        }

        // Add user message to UI immediately
        appState.addMessage('user', content);
        this.messageInput.value = '';
        this.messageInput.style.height = 'auto';

        appState.setStreaming(true);

        // Add placeholder assistant message for live updates
        const assistantMsg = appState.addMessage('assistant', '');
        this.renderConversation();
        this._scrollToBottom();

        try {
            await this._streamResponse(content, assistantMsg);
        } catch (err) {
            assistantMsg.content = `Connection error: ${err.message}`;
            this.renderConversation();
        } finally {
            // A dropped stream ends the wait on the server too; don't leave buttons that do nothing.
            this._hideApprovalCard();
            appState.setStreaming(false);
            // Hard 14: Refresh model info after request (model may have been active during stream)
            this._loadModelInfo();
        }
    }

    async _streamResponse(userMessage, assistantMsg) {
        // Hard 11: Pass planning_mode from UI selector to backend.
        // Hard 15: NO heuristic here — the backend (ollama_agent.py) decides what to do with it.
        const planningMode = document.getElementById('planning-mode-select')?.value || 'AUTO';

        const response = await fetch('/api/chat/stream', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message: userMessage, planning_mode: planningMode }),
        });

        if (!response.ok) {
            const err = await response.json().catch(() => ({ error: 'Server error' }));
            assistantMsg.content = `Error: ${err.error || 'Unknown server error'}`;
            this.renderConversation();
            return;
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';

        // Track active tool executions by id
        const activeToolExecs = {};

        while (true) {
            const { value, done } = await reader.read();
            if (done) break;

            buffer += decoder.decode(value, { stream: true });

            // SSE frames are separated by double newlines
            const frames = buffer.split(/\r?\n\r?\n/);
            buffer = frames.pop(); // keep last incomplete frame

            for (const frame of frames) {
                const line = frame.trim();
                if (!line.startsWith('data:')) continue;

                const jsonStr = line.slice(5).trim();
                if (!jsonStr) continue;

                let event;
                try {
                    event = JSON.parse(jsonStr);
                } catch (e) {
                    continue;
                }

                this._handleEvent(event, assistantMsg, activeToolExecs);
            }
        }
    }

    _handleEvent(event, assistantMsg, activeToolExecs) {
        switch (event.type) {
            case 'request_start':
                // Tool activity belongs to the reply it produced, so it survives re-renders.
                assistantMsg.activity = { key: `act-${Date.now()}`, open: false, steps: [] };
                break;

            case 'pipeline_state':
                this._recordStep(assistantMsg, event.stage, { kind: 'stage', ...event });
                this._showStageModel(event);
                break;

            case 'assistant_start':
                if (!assistantMsg.content) {
                    assistantMsg.content = '';
                }
                break;

            case 'assistant_delta':
                assistantMsg.content += (event.content || '');
                this.renderConversation();
                break;

            case 'assistant_complete':
                this.renderConversation();
                break;

            case 'tool_approval_required':
                this._showApprovalCard(event);
                this._recordStep(assistantMsg, event.id, {
                    kind: 'tool',
                    status: 'awaiting',
                    server: event.server,
                    tool: event.tool,
                    args: event.arguments,
                });
                break;

            case 'tool_approval_resolved': {
                if (this.approval?.id === event.id) this._hideApprovalCard();
                if (event.approved) break;
                // A call that never ran still belongs in the activity log, so it shows what was refused.
                const reason = {
                    denied: 'Denied by you',
                    timed_out: 'Not approved in time',
                    cancelled: 'Stopped before it ran',
                }[event.decision] || 'Not approved';
                const exec = appState.addToolExecution(event.server, event.tool, event.arguments || {});
                appState.failToolExecution(exec.id, reason);
                this._recordStep(assistantMsg, event.id, {
                    kind: 'tool',
                    status: 'denied',
                    server: event.server,
                    tool: event.tool,
                    args: event.arguments,
                    error: reason,
                });
                break;
            }

            case 'tool_call_start': {
                const exec = appState.addToolExecution(
                    event.server,
                    event.tool,
                    event.arguments || {}
                );
                exec.id = event.id;
                activeToolExecs[event.id] = exec;

                // Skip the internal router/worker pseudo-calls
                if (event.server !== 'router' && event.server !== 'worker') {
                    this._recordStep(assistantMsg, event.id, {
                        kind: 'tool',
                        status: 'running',
                        server: event.server,
                        tool: event.tool,
                        args: event.arguments,
                        approval: event.approval,
                        startedAt: Date.now(),
                    });
                }
                break;
            }

            case 'plan_created':
                appState.addWorkerPlan(event.steps);
                break;

            case 'tool_call_result': {
                const exec = activeToolExecs[event.id];
                if (exec) {
                    appState.completeToolExecution(exec.id, event.result);
                }
                if (event.server !== 'router' && event.server !== 'worker') {
                    this._recordStep(assistantMsg, event.id, {
                        status: 'completed',
                        result: event.result,
                        endedAt: Date.now(),
                    });
                }
                break;
            }

            case 'tool_call_error': {
                const exec = activeToolExecs[event.id];
                if (exec) {
                    appState.failToolExecution(exec.id, event.error);
                }
                if (event.server !== 'router' && event.server !== 'worker') {
                    this._recordStep(assistantMsg, event.id, {
                        kind: 'tool',
                        status: 'failed',
                        server: event.server,
                        tool: event.tool,
                        error: event.error,
                        endedAt: Date.now(),
                    });
                }
                break;
            }

            case 'request_error':
                assistantMsg.content = assistantMsg.content
                    ? assistantMsg.content + `\n\n⚠️ ${event.error}`
                    : `⚠️ Error: ${event.error}`;
                this._settleSteps(assistantMsg, 'failed', event.error);
                this.renderConversation();
                break;

            case 'request_complete':
                if (event.cancelled && !assistantMsg.content) {
                    assistantMsg.content = 'Stopped.';
                }
                this._settleSteps(assistantMsg, event.cancelled ? 'stopped' : 'completed');
                this.renderConversation();
                break;
        }
    }

    // =========================================================================
    // Tool call approval — docked above the composer so it stays in view and
    // survives renderConversation(), which rebuilds the message list.
    // =========================================================================

    async _loadApprovalMode() {
        const select = this.approvalModeSelect;
        if (!select) return;
        try {
            const response = await fetch('/api/settings/tool-approval');
            const body = await response.json();
            this._showApprovalMode(body.mode);
            select.disabled = !body.available;
            // The agent may still be connecting to MCP servers; try again shortly.
            if (!body.available) setTimeout(() => this._loadApprovalMode(), 3000);
        } catch (e) {
            setTimeout(() => this._loadApprovalMode(), 3000);
        }
    }

    _showApprovalMode(mode) {
        const select = this.approvalModeSelect;
        if (!select || !['manual', 'auto'].includes(mode)) return;
        select.value = mode;
        select.dataset.mode = mode;
        select.title = mode === 'auto'
            ? 'Auto: tool calls run without asking. Switch to Manual to approve each one.'
            : 'Manual: you approve each tool call. Switch to Auto to let them run without asking.';
    }

    async _setApprovalMode(mode) {
        const select = this.approvalModeSelect;
        const previous = select.dataset.mode || 'manual';
        select.disabled = true;
        try {
            const response = await fetch('/api/settings/tool-approval', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ mode }),
            });
            const body = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(body.error || `Server returned ${response.status}`);
            this._showApprovalMode(body.mode);
        } catch (error) {
            // Never show a mode the server is not actually in.
            this._showApprovalMode(previous);
            window.alert(`Could not change the tool call mode: ${error.message}`);
        } finally {
            select.disabled = false;
        }
    }

    _setApprovalAttention(on) {
        // The card lives on Home. From another page, the nav badge and the tab title say Jarvis is waiting.
        const homeNav = document.querySelector('.nav-item[data-page="home"]');
        let badge = homeNav?.querySelector('.nav-approval-badge');
        if (on && homeNav && !badge) {
            badge = document.createElement('span');
            badge.className = 'nav-approval-badge';
            badge.textContent = 'Approve';
            badge.title = 'A tool call is waiting for your approval';
            homeNav.appendChild(badge);
        } else if (!on && badge) {
            badge.remove();
        }
        const prefix = '(Approval needed) ';
        if (on && !document.title.startsWith(prefix)) document.title = prefix + document.title;
        if (!on && document.title.startsWith(prefix)) document.title = document.title.slice(prefix.length);
    }

    _showApprovalCard(event) {
        this._hideApprovalCard();
        this._setApprovalAttention(true);

        const args = event.arguments && Object.keys(event.arguments).length
            ? JSON.stringify(event.arguments, null, 2)
            : null;
        const outside = Array.isArray(event.outside_workspace) ? event.outside_workspace : [];
        const workspaceName = String(event.workspace || '').split(/[\\/]+/).filter(Boolean).pop() || 'your workspace';
        const title = outside.length
            ? 'Allow Jarvis outside your workspace?'
            : 'Allow Jarvis to run this tool?';
        const outsideNote = outside.length
            ? `<div class="approval-outside">
                   <span>This reaches outside <strong>${this._esc(workspaceName)}</strong>:</span>
                   ${outside.map((p) => `<code>${this._esc(p)}</code>`).join('')}
                   <span class="approval-outside-hint">Approving allows this one call only.</span>
               </div>`
            : '';
        const card = document.createElement('div');
        card.className = 'approval-card';
        card.tabIndex = -1;
        card.setAttribute('role', 'alertdialog');
        card.setAttribute('aria-labelledby', 'approval-title');
        card.setAttribute('aria-describedby', 'approval-tool');
        card.innerHTML = `
            <div class="approval-header">
                <span class="approval-icon" aria-hidden="true">⚠</span>
                <span class="approval-title" id="approval-title">${title}</span>
                <span class="approval-countdown" aria-live="off"></span>
            </div>
            <div class="approval-tool" id="approval-tool">
                <span class="approval-server">${this._esc(event.server || 'unknown')}</span>
                <code class="approval-tool-name">${this._esc(event.tool || '')}</code>
            </div>
            ${outsideNote}
            ${args
                ? `<pre class="approval-args">${this._esc(args)}</pre>`
                : '<div class="approval-no-args">No arguments</div>'}
            <div class="approval-error" role="alert" hidden></div>
            <div class="approval-actions">
                <span class="approval-hint">Jarvis is paused until you answer · Esc denies</span>
                <button type="button" class="approval-btn approval-deny">Deny</button>
                <button type="button" class="approval-btn approval-approve">Approve</button>
            </div>
        `;

        const approveBtn = card.querySelector('.approval-approve');
        const denyBtn = card.querySelector('.approval-deny');
        approveBtn.addEventListener('click', () => this._answerApproval(event.id, true));
        denyBtn.addEventListener('click', () => this._answerApproval(event.id, false));
        card.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                this._answerApproval(event.id, false);
            }
        });

        const composer = this.composerContainer.querySelector('.composer') || this.composerContainer;
        composer.insertBefore(card, composer.firstChild);

        this.approval = { id: event.id, node: card, timer: null, busy: false };
        this._startApprovalCountdown(card, Number(event.timeout_seconds));
        // Focus the card, not Approve: a stray Enter must not run a tool.
        card.focus({ preventScroll: true });
    }

    _startApprovalCountdown(card, seconds) {
        const el = card.querySelector('.approval-countdown');
        if (!el || !Number.isFinite(seconds) || seconds <= 0) return;
        const deadline = Date.now() + seconds * 1000;
        const tick = () => {
            const left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
            el.textContent = `Auto-denies in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
        };
        tick();
        this.approval.timer = setInterval(tick, 1000);
    }

    _hideApprovalCard() {
        this._setApprovalAttention(false);
        if (!this.approval) return;
        clearInterval(this.approval.timer);
        this.approval.node.remove();
        this.approval = null;
    }

    async _answerApproval(id, approved) {
        const approval = this.approval;
        if (!approval || approval.id !== id || approval.busy) return;
        approval.busy = true;

        const card = approval.node;
        const buttons = card.querySelectorAll('.approval-btn');
        const errorEl = card.querySelector('.approval-error');
        buttons.forEach((b) => { b.disabled = true; });
        errorEl.hidden = true;
        card.querySelector(approved ? '.approval-approve' : '.approval-deny').textContent =
            approved ? 'Approving…' : 'Denying…';

        try {
            const response = await fetch('/api/chat/approval', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id, approved }),
            });
            if (response.ok || response.status === 409) {
                // The card goes when the stream reports the outcome (tool_approval_resolved).
                // 409 means it was already settled (timed out or stopped); that event is on its way.
                return;
            }
            const body = await response.json().catch(() => ({}));
            throw new Error(body.error || `Server returned ${response.status}`);
        } catch (error) {
            if (this.approval !== approval) return;
            approval.busy = false;
            buttons.forEach((b) => { b.disabled = false; });
            card.querySelector('.approval-approve').textContent = 'Approve';
            card.querySelector('.approval-deny').textContent = 'Deny';
            errorEl.textContent = `Could not send your answer: ${error.message}`;
            errorEl.hidden = false;
        }
    }

    // =========================================================================
    // Tool activity: a compact, collapsible card above the reply it belongs to.
    // Steps are stored on the message, so the card survives every re-render and
    // stays with its reply when later messages arrive.
    // =========================================================================

    _recordStep(message, id, patch) {
        if (!message.activity) {
            message.activity = { key: `act-${Date.now()}`, open: false, steps: [] };
        }
        let step = message.activity.steps.find((s) => s.id === id);
        if (!step) {
            step = { id, kind: 'tool', open: false };
            message.activity.steps.push(step);
        }
        Object.assign(step, patch);
        this._refreshActivity(message);
    }

    // When the request ends, nothing can still be running or waiting.
    _settleSteps(message, outcome, error) {
        const steps = message.activity?.steps || [];
        steps.forEach((step) => {
            if (step.status === 'running' || step.status === 'awaiting' || step.status === 'pending') {
                step.status = outcome === 'completed' ? 'completed' : outcome;
                if (error && outcome === 'failed') step.error = step.error || error;
                step.endedAt = step.endedAt || Date.now();
            }
        });
    }

    // Header model names, when the backend reports them through pipeline stages.
    _showStageModel(event) {
        const el = document.getElementById('header-model-info');
        if (!el || !event.model) return;
        if (event.stage === 'router') el.dataset.routerModel = event.model;
        if (event.stage === 'worker') el.dataset.workerModel = event.model;
        if (el.dataset.routerModel || el.dataset.workerModel) {
            el.textContent = `Router: ${el.dataset.routerModel || '—'} · Worker: ${el.dataset.workerModel || '—'}`;
        }
    }

    _refreshActivity(message) {
        const key = message.activity?.key;
        const node = key && this.conversationContainer.querySelector(`[data-activity="${key}"]`);
        if (!node) {
            this.renderConversation();
            return;
        }
        const keepBottom = this._isNearBottom();
        node.outerHTML = this._renderActivity(message);
        if (keepBottom) this._scrollToBottom();
    }

    _setupActivityToggles() {
        // One delegated listener: the conversation is redrawn often, the container is not.
        this.conversationContainer.addEventListener('click', (event) => {
            const toggle = event.target.closest('[data-activity-toggle], [data-step-toggle]');
            if (!toggle) return;
            const card = toggle.closest('[data-activity]');
            const message = appState.getMessages().find((m) => m.activity?.key === card?.dataset.activity);
            if (!message) return;
            if (toggle.hasAttribute('data-activity-toggle')) {
                message.activity.open = !message.activity.open;
            } else {
                const step = message.activity.steps.find((s) => String(s.id) === toggle.dataset.stepToggle);
                if (step) step.open = !step.open;
            }
            card.outerHTML = this._renderActivity(message);
            const again = this.conversationContainer.querySelector(
                toggle.hasAttribute('data-activity-toggle')
                    ? `[data-activity="${message.activity.key}"] [data-activity-toggle]`
                    : `[data-activity="${message.activity.key}"] [data-step-toggle="${CSS.escape(toggle.dataset.stepToggle)}"]`
            );
            again?.focus({ preventScroll: true });
        });
    }

    _serverName(serverId) {
        const server = appState.mcpServers.find((s) => s.id === serverId);
        return server?.name || serverId || '';
    }

    _toolLabel(step) {
        if (step.kind === 'stage') {
            const names = { planner: 'Planner', router: 'Router', tool_search: 'Tool discovery', tool_selection: 'Tool selection', worker: 'Worker' };
            return names[step.id] || String(step.id).replace(/_/g, ' ');
        }
        const name = String(step.tool || 'tool').replace(/[_-]+/g, ' ').trim();
        return name.charAt(0).toUpperCase() + name.slice(1);
    }

    _duration(step) {
        if (!step.startedAt || !step.endedAt) return '';
        const ms = step.endedAt - step.startedAt;
        return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
    }

    _activitySummary(tools) {
        const count = (status) => tools.filter((t) => t.status === status).length;
        const awaiting = tools.find((t) => t.status === 'awaiting');
        if (awaiting) {
            return { tone: 'awaiting', iconName: 'clock', text: `Waiting for your approval · ${this._toolLabel(awaiting)}` };
        }
        const running = [...tools].reverse().find((t) => t.status === 'running');
        if (running) {
            return { tone: 'running', iconName: null, text: `Running ${this._toolLabel(running)}…` };
        }
        const failed = count('failed');
        const denied = count('denied');
        const stopped = count('stopped');
        // A denied call never ran, so it is not "used".
        const ran = tools.length - denied;
        const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
        const parts = [];
        if (ran) parts.push(`Used ${plural(ran, 'tool')}`);
        if (failed) parts.push(`${failed} failed`);
        if (denied) parts.push(ran ? `${denied} denied` : `Denied ${plural(denied, 'tool call')}`);
        if (stopped) parts.push(`${stopped} stopped`);
        let tone = 'done';
        let iconName = 'check';
        if (failed) { tone = 'failed'; iconName = 'alert'; }
        else if (denied || stopped) { tone = 'denied'; iconName = denied === tools.length ? 'x' : 'alert'; }
        return { tone, iconName, text: parts.join(' · ') };
    }

    _renderActivity(message) {
        const activity = message.activity;
        const steps = activity?.steps || [];
        if (!steps.length) return '';
        const tools = steps.filter((s) => s.kind === 'tool');
        const summary = tools.length
            ? this._activitySummary(tools)
            : { tone: 'running', iconName: null, text: 'Working…' };

        // A few server icons hint at what was used without opening the card.
        const servers = [...new Set(tools.map((t) => t.server).filter(Boolean))].slice(0, 3);
        const serverIcons = servers
            .map((id) => `<span class="activity-server" title="${this._esc(this._serverName(id))}">${serverIcon(id)}</span>`)
            .join('');
        const lead = summary.iconName
            ? `<span class="activity-lead">${icon(summary.iconName)}</span>`
            : '<span class="activity-lead"><span class="activity-spinner"></span></span>';

        const list = activity.open
            ? `<div class="activity-steps">${steps.map((step) => this._renderStep(step)).join('')}</div>`
            : '';

        return `
            <div class="tool-activity tone-${summary.tone}${activity.open ? ' open' : ''}" data-activity="${activity.key}">
                <button type="button" class="activity-toggle" data-activity-toggle aria-expanded="${activity.open}">
                    ${lead}
                    <span class="activity-text">${this._esc(summary.text)}</span>
                    <span class="activity-servers">${serverIcons}</span>
                    <span class="activity-caret">${icon('chevron')}</span>
                </button>
                ${list}
            </div>
        `;
    }

    _renderStep(step) {
        const statusText = {
            running: 'Running',
            awaiting: 'Needs approval',
            completed: 'Done',
            failed: 'Failed',
            denied: step.error || 'Denied',
            stopped: 'Stopped',
            skipped: 'Skipped',
            pending: 'Pending',
        }[step.status] || step.status || '';
        const duration = this._duration(step);
        const lead = step.kind === 'tool' ? serverIcon(step.server) : icon('sparkle');
        const server = step.kind === 'tool'
            ? `<span class="step-server">${this._esc(this._serverName(step.server))}</span>`
            : '';
        const body = step.open ? `<div class="step-body">${this._renderStepDetails(step)}</div>` : '';

        return `
            <div class="activity-step status-${this._esc(step.status || 'pending')}${step.open ? ' open' : ''}">
                <button type="button" class="step-head" data-step-toggle="${this._esc(step.id)}" aria-expanded="${Boolean(step.open)}">
                    <span class="step-icon">${lead}</span>
                    <span class="step-name">${this._esc(this._toolLabel(step))}</span>
                    ${server}
                    <span class="step-status"><span class="step-dot"></span>${this._esc(statusText)}${duration ? ` · ${duration}` : ''}</span>
                    <span class="step-caret">${icon('chevron')}</span>
                </button>
                ${body}
            </div>
        `;
    }

    _renderStepDetails(step) {
        const rows = [];
        const pre = (value) => {
            const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
            const cut = text.length > 1500 ? `${text.slice(0, 1500)}\n… (${text.length - 1500} more characters)` : text;
            return `<pre class="step-pre">${this._esc(cut)}</pre>`;
        };

        if (step.kind === 'tool') {
            rows.push(`<div class="step-meta"><span>Tool</span><code>${this._esc(`${step.server}__${step.tool}`)}</code></div>`);
            const approval = { auto: 'Ran automatically (Auto mode)', approved: 'Approved by you' }[step.approval];
            if (approval) rows.push(`<div class="step-meta"><span>Approval</span>${approval}</div>`);
            if (step.args && Object.keys(step.args).length) rows.push(`<div class="step-label">Arguments</div>${pre(step.args)}`);
            else rows.push('<div class="step-meta"><span>Arguments</span>none</div>');
            if (step.result !== undefined) rows.push(`<div class="step-label">Result</div>${pre(step.result)}`);
            if (step.error) rows.push(`<div class="step-error">${icon('alert')}<span>${this._esc(step.error)}</span></div>`);
        } else {
            if (step.model) rows.push(`<div class="step-meta"><span>Model</span>${this._esc(step.model)}</div>`);
            const decision = step.decision || step.result;
            if (decision) rows.push(pre(decision));
            if (step.tools?.length) rows.push(`<div class="step-label">Selected</div>${pre(step.tools.join('\n'))}`);
            if (step.error) rows.push(`<div class="step-error">${icon('alert')}<span>${this._esc(step.error)}</span></div>`);
            if (!rows.length) rows.push('<div class="step-meta">No details.</div>');
        }
        return rows.join('');
    }

    _esc(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    // The scrolling element is the conversation's parent.
    get _scroller() {
        return this.conversationContainer.parentElement || this.conversationContainer;
    }

    _isNearBottom() {
        const el = this._scroller;
        return el.scrollHeight - el.scrollTop - el.clientHeight < 140;
    }

    _scrollToBottom() {
        setTimeout(() => {
            const el = this._scroller;
            el.scrollTop = el.scrollHeight;
        }, 0);
    }

    // =========================================================================
    // Conversation rendering
    // Hard 11: Pipeline node is a live DOM element stored in memory —
    //          renderConversation() re-inserts it without losing stage references.
    // =========================================================================

    renderConversation() {
        const messages = appState.getMessages();
        const keepBottom = this._isNearBottom();

        if (messages.length === 0) {
            this.conversationContainer.innerHTML = this._renderEmptyState();
            this.setupSuggestionListeners();
            return;
        }

        const last = messages[messages.length - 1];
        this.conversationContainer.innerHTML = messages
            .map((msg) => this.createMessageElement(msg, msg === last))
            .join('');

        if (keepBottom) this._scrollToBottom();
    }

    _renderEmptyState() {
        const hour = new Date().getHours();
        const greeting = hour < 5 ? 'Working late' : hour < 12 ? 'Good morning' : hour < 17 ? 'Good afternoon' : 'Good evening';
        const suggestions = [
            ['research', 'search', 'Research something', 'Find and summarise what is new'],
            ['compare', 'scale', 'Compare products', 'Specs, prices and trade-offs'],
            ['files', 'folder', 'Manage my files', 'Find, read and organise files'],
            ['message', 'message', 'Send a message', 'Draft and send on WhatsApp'],
        ];
        return `
            <div class="empty-state">
                <div class="empty-state-mark">
                    <svg viewBox="0 0 40 40" aria-hidden="true">
                        <circle cx="20" cy="20" r="17" fill="none" stroke="currentColor" stroke-width="1.6" opacity="0.3"/>
                        <circle cx="20" cy="20" r="11" fill="none" stroke="currentColor" stroke-width="1.6" opacity="0.6"/>
                        <circle cx="20" cy="20" r="5" fill="currentColor"/>
                    </svg>
                </div>
                <h2>${greeting}</h2>
                <p>What can I help you with today?</p>
                <div class="suggestion-cards">
                    ${suggestions.map(([key, iconName, title, hint]) => `
                        <button type="button" class="suggestion-card" data-suggestion="${key}">
                            <span class="suggestion-icon">${icon(iconName)}</span>
                            <span class="suggestion-copy">
                                <span class="suggestion-text">${title}</span>
                                <span class="suggestion-hint">${hint}</span>
                            </span>
                        </button>`).join('')}
                </div>
            </div>
        `;
    }

    createMessageElement(message, isLast = false) {
        const isUser = message.role === 'user';
        const time = this.formatTime(message.timestamp);
        this.seenMessages ??= new Set();
        const enter = this.seenMessages.has(message) ? '' : ' enter';
        this.seenMessages.add(message);

        if (isUser) {
            return `
                <div class="message user${enter}">
                    <div class="message-content">
                        <div class="message-bubble">
                            <div class="message-text">${this.formatContent(message.content)}</div>
                        </div>
                        <div class="message-time">${time}</div>
                    </div>
                </div>
            `;
        }

        const thinking = !message.content && isLast && appState.isStreaming;
        const text = message.content
            ? `<div class="message-bubble"><div class="message-text">${this.formatContent(message.content)}</div></div>`
            : thinking
                ? '<div class="typing" aria-label="Jarvis is thinking"><span></span><span></span><span></span></div>'
                : '';

        return `
            <div class="message assistant${enter}">
                <div class="message-avatar" aria-hidden="true">
                    <svg viewBox="0 0 40 40"><circle cx="20" cy="20" r="11" fill="none" stroke="currentColor" stroke-width="3" opacity="0.55"/><circle cx="20" cy="20" r="5" fill="currentColor"/></svg>
                </div>
                <div class="message-content">
                    ${this._renderActivity(message)}
                    ${text}
                    ${message.content ? `<div class="message-time">${time}</div>` : ''}
                </div>
            </div>
        `;
    }

    formatContent(content) {
        let formatted = content
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;')
            .replace(/\n/g, '<br>')
            .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
            .replace(/\*(.*?)\*/g, '<em>$1</em>')
            // Replies can quote web pages, so only ordinary links become clickable.
            .replace(/\[(.*?)\]\(((?:https?:\/\/|mailto:).*?)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
            .replace(/`(.*?)`/g, '<code>$1</code>')
            .replace(/^- (.*?)$/gm, '<li>$1</li>')
            .replace(/(<li>.*?<\/li>)/s, '<ul>$1</ul>');

        return formatted;
    }

    formatTime(date) {
        if (!date) return 'just now';
        const now = new Date();
        const diff = now - date;
        const minutes = Math.floor(diff / 60000);
        const hours = Math.floor(diff / 3600000);

        if (minutes < 1) {
            return 'just now';
        } else if (minutes < 60) {
            return `${minutes}m ago`;
        } else if (hours < 24) {
            return `${hours}h ago`;
        } else {
            return date.toLocaleDateString();
        }
    }

    onStreamingStateChanged() {
        // The "thinking" dots depend on whether a reply is still streaming.
        if (!appState.isStreaming) this.renderConversation();
        this.clearChatBtn.disabled = appState.isStreaming;
        if (appState.isStreaming) {
            this.sendBtn.disabled = true;
            this.sendBtn.style.display = 'none';
            this.stopBtn.style.display = '';
            this.messageInput.disabled = true;
        } else {
            this.sendBtn.disabled = false;
            this.sendBtn.style.display = '';
            this.stopBtn.style.display = 'none';
            this.messageInput.disabled = false;
            this.messageInput.focus();
        }
    }

    setupSuggestionListeners() {
        document.querySelectorAll('.suggestion-card').forEach((card) => {
            card.addEventListener('click', () => {
                const suggestion = card.dataset.suggestion;
                this.insertSuggestion(suggestion);
            });
        });
    }
}

const chatInterface = new ChatInterface();