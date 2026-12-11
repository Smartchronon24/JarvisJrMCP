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

        // Pipeline state: kept in memory, never reconstructed from DOM
        this.currentPipeline = null;

        // The tool call waiting for the user's answer: { id, node, timer }
        this.approval = null;

        this.setupEventListeners();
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

            this.currentPipeline = null;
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
                // Hard 11: Create pipeline widget at the start of every real request
                this.currentPipeline = this._createPipelineWidget();
                break;

            case 'pipeline_state':
                // Hard 11/12/13: All stage transitions go through one handler — no branching in JS
                if (this.currentPipeline) this._updatePipelineStage(this.currentPipeline, event);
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
                if (this.currentPipeline) {
                    this._updatePipelineStage(this.currentPipeline, {
                        stage: `mcp__${event.id}`,
                        status: 'awaiting',
                        _is_mcp_call: true,
                        _tool_name: event.tool,
                        _server: event.server,
                        _args: event.arguments,
                    });
                }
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
                if (this.currentPipeline) {
                    this._updatePipelineStage(this.currentPipeline, {
                        stage: `mcp__${event.id}`,
                        status: 'denied',
                        _is_mcp_call: true,
                        _error: reason,
                    });
                }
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

                // Show MCP tool execution in pipeline (skip internal router/worker pseudo-calls)
                if (this.currentPipeline && event.server !== 'router' && event.server !== 'worker') {
                    this._updatePipelineStage(this.currentPipeline, {
                        stage: `mcp__${event.id}`,
                        status: 'running',
                        _is_mcp_call: true,
                        _tool_name: event.tool,
                        _server: event.server,
                        _args: event.arguments,
                        _approval: event.approval,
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
                    if (this.currentPipeline && event.server !== 'router' && event.server !== 'worker') {
                        this._updatePipelineStage(this.currentPipeline, {
                            stage: `mcp__${event.id}`,
                            status: 'completed',
                            _is_mcp_call: true,
                            _result: event.result,
                        });
                    }
                }
                break;
            }

            case 'tool_call_error': {
                const exec = activeToolExecs[event.id];
                if (exec) {
                    appState.failToolExecution(exec.id, event.error);
                    if (this.currentPipeline && event.server !== 'router' && event.server !== 'worker') {
                        this._updatePipelineStage(this.currentPipeline, {
                            stage: `mcp__${event.id}`,
                            status: 'failed',
                            _is_mcp_call: true,
                            _error: event.error,
                        });
                    }
                    // Hard 12: If router explicitly failed, mark remaining stages skipped
                    if (event.server === 'router') {
                        this._markRemainingSkipped(this.currentPipeline, ['tool_search', 'tool_selection', 'worker']);
                    }
                }
                break;
            }

            case 'request_error':
                assistantMsg.content = assistantMsg.content
                    ? assistantMsg.content + `\n\n⚠️ ${event.error}`
                    : `⚠️ Error: ${event.error}`;
                this.renderConversation();
                // Hard 12: On any request_error, ensure pipeline shows the failure state
                if (this.currentPipeline) {
                    this._markPipelineErrored(this.currentPipeline, event.error);
                }
                break;

            case 'request_complete':
                if (event.cancelled && !assistantMsg.content) {
                    assistantMsg.content = 'Stopped.';
                }
                this.renderConversation();
                // Hard 11: Pin the pipeline permanently after completion — don't auto-dismiss
                this.currentPipeline = null;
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
        const card = document.createElement('div');
        card.className = 'approval-card';
        card.tabIndex = -1;
        card.setAttribute('role', 'alertdialog');
        card.setAttribute('aria-labelledby', 'approval-title');
        card.setAttribute('aria-describedby', 'approval-tool');
        card.innerHTML = `
            <div class="approval-header">
                <span class="approval-icon" aria-hidden="true">⚠</span>
                <span class="approval-title" id="approval-title">Allow Jarvis to run this tool?</span>
                <span class="approval-countdown" aria-live="off"></span>
            </div>
            <div class="approval-tool" id="approval-tool">
                <span class="approval-server">${this._esc(event.server || 'unknown')}</span>
                <code class="approval-tool-name">${this._esc(event.tool || '')}</code>
            </div>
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
    // Pipeline Widget — created once per request, mutated in-place via stage map
    // Hard 11: All updates go directly to the live DOM node via stored refs.
    //          renderConversation() re-inserts the node from memory, not innerHTML.
    // =========================================================================

    _createPipelineWidget() {
        const id = 'pipeline-' + Date.now();
        const wrapper = document.createElement('div');
        wrapper.className = 'message pipeline-message';
        wrapper.id = id;
        wrapper.innerHTML = `
            <div class="message-avatar pipeline-avatar">⚙</div>
            <div class="message-content pipeline-content">
                <div class="pipeline-container">
                    <div class="pipeline-header">
                        <span>Execution Pipeline</span>
                        <span class="pipeline-mode-badge" id="${id}-mode"></span>
                    </div>
                    <div class="pipeline-stages" id="${id}-stages"></div>
                </div>
            </div>
        `;

        this.conversationContainer.appendChild(wrapper);
        this._scrollToBottom();

        // Set planning mode badge
        const modeEl = wrapper.querySelector(`#${id}-mode`);
        const mode = document.getElementById('planning-mode-select')?.value || 'AUTO';
        if (modeEl) {
            modeEl.textContent = `Planning: ${mode}`;
            modeEl.dataset.mode = mode;
        }

        return {
            id,
            node: wrapper,
            stagesContainer: wrapper.querySelector(`#${id}-stages`),
            // Hard 13: stages map stores full data, not just DOM references
            stages: {},   // stageName → { node, iconEl, statusEl, detailsEl, data }
        };
    }

    _updatePipelineStage(pipeline, event) {
        if (!pipeline || !pipeline.stagesContainer) return;

        const { stage, status } = event;
        let stageEntry = pipeline.stages[stage];

        if (!stageEntry) {
            // Create stage row
            const stageNode = document.createElement('div');
            stageNode.className = 'pipeline-stage';
            stageNode.id = `${pipeline.id}-stage-${CSS.escape(stage)}`;

            // Determine human-readable label
            const label = this._stageLabel(stage, event);

            stageNode.innerHTML = `
                <div class="stage-icon pending">●</div>
                <div class="stage-content">
                    <div class="stage-title">
                        <span class="stage-label">${label}</span>
                        <span class="stage-status-text"></span>
                    </div>
                    <div class="stage-details"></div>
                </div>
            `;

            // Toggle details on click
            const titleEl = stageNode.querySelector('.stage-title');
            const detailsEl = stageNode.querySelector('.stage-details');
            titleEl.addEventListener('click', () => detailsEl.classList.toggle('expanded'));

            pipeline.stagesContainer.appendChild(stageNode);

            stageEntry = {
                node: stageNode,
                iconEl: stageNode.querySelector('.stage-icon'),
                statusEl: stageNode.querySelector('.stage-status-text'),
                labelEl: stageNode.querySelector('.stage-label'),
                detailsEl,
                // Hard 13: store raw data payload — safe reference even after DOM mutations
                data: {},
            };
            pipeline.stages[stage] = stageEntry;
        }

        // Update icon & status
        const icons = { running: '●', completed: '✓', failed: '⚠', skipped: '○', pending: '●', awaiting: '?', denied: '✕' };
        const statusText = { awaiting: 'awaiting approval' };
        stageEntry.iconEl.textContent = icons[status] || '●';
        stageEntry.iconEl.className = `stage-icon ${status}`;
        stageEntry.statusEl.textContent = statusText[status] || status;

        // Merge new data into stored data
        Object.assign(stageEntry.data, event);

        // Rebuild details HTML from stored data (Hard 13: uses server-provided data only)
        this._renderStageDetails(stage, stageEntry);

        // Hard 14: Update header model info when worker starts
        if (stage === 'worker' && event.model) {
            const el = document.getElementById('header-model-info');
            if (el) {
                // Keep both router and worker models visible
                const current = el.dataset.routerModel || '';
                el.textContent = `Router: ${current} · Worker: ${event.model}`;
                el.dataset.workerModel = event.model;
            }
        }
        if (stage === 'router' && event.model) {
            const el = document.getElementById('header-model-info');
            if (el) {
                el.dataset.routerModel = event.model;
                const worker = el.dataset.workerModel || '—';
                el.textContent = `Router: ${event.model} · Worker: ${worker}`;
            }
        }

        this._scrollToBottom();
    }

    _stageLabel(stage, event) {
        // Hard 15: Only label/display logic here, no decision logic
        if (stage === 'planner') return 'Planner';
        if (stage === 'router') return 'Router';
        if (stage === 'tool_search') return 'Tool Discovery';
        if (stage === 'tool_selection') return 'Tool Selection';
        if (stage === 'worker') return 'Worker';
        if (stage.startsWith('mcp__')) return `MCP: ${event._tool_name || stage.replace('mcp__', '')}`;
        return stage.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
    }

    _renderStageDetails(stage, stageEntry) {
        const d = stageEntry.data;
        let html = '';

        // Hard 14: Always display model if provided by backend
        if (d.model) {
            html += `<div class="detail-row"><span class="detail-key">Model</span><span class="detail-val">${this._esc(d.model)}</span></div>`;
        }

        if (stage === 'planner') {
            if (d.mode) {
                html += `<div class="detail-row"><span class="detail-key">Mode</span><span class="detail-val">${this._esc(d.mode)}</span></div>`;
            }
            if (d.result) {
                html += `<div class="detail-row"><span class="detail-key">Goal</span><span class="detail-val">${this._esc(d.result.goal || '')}</span></div>`;
                if (d.result.complexity) {
                    html += `<div class="detail-row"><span class="detail-key">Complexity</span><span class="detail-val">${this._esc(d.result.complexity)}</span></div>`;
                }
                if (d.result.steps?.length) {
                    html += `<div class="detail-section-title">Steps</div>`;
                    html += d.result.steps.map((s, i) => `<div class="detail-step">${i + 1}. ${this._esc(s)}</div>`).join('');
                }
                if (d.result.capabilities?.length) {
                    html += `<div class="detail-row"><span class="detail-key">Capabilities</span><span class="detail-val">${d.result.capabilities.map(c => `<span class="pill">${this._esc(c)}</span>`).join(' ')}</span></div>`;
                }
            }
            if (d.error) html += `<div class="detail-error">⚠ ${this._esc(d.error)}</div>`;
        }

        else if (stage === 'router') {
            if (d.decision) {
                html += `<div class="detail-row"><span class="detail-key">Task</span><span class="detail-val">${this._esc(d.decision.task_type || '—')}</span></div>`;
                html += `<div class="detail-row"><span class="detail-key">Action</span><span class="detail-val">${this._esc(d.decision.action || '—')}</span></div>`;
                if (d.decision.capabilities?.length) {
                    html += `<div class="detail-row"><span class="detail-key">Capabilities</span><span class="detail-val">${d.decision.capabilities.map(c => `<span class="pill">${this._esc(c)}</span>`).join(' ')}</span></div>`;
                }
                if (d.decision.reason) {
                    html += `<div class="detail-row"><span class="detail-key">Reason</span><span class="detail-val">${this._esc(d.decision.reason)}</span></div>`;
                }
            }
            if (d.status === 'failed') {
                html += `<div class="detail-warn">⚠ Fallback single-agent mode activated</div>`;
            }
        }

        else if (stage === 'tool_search') {
            if (d.count !== undefined) {
                html += `<div class="detail-row"><span class="detail-key">Candidates found</span><span class="detail-val">${d.count}</span></div>`;
                if (d.count === 0) {
                    html += `<div class="detail-warn">No semantic matches — using full capability set</div>`;
                }
            }
        }

        else if (stage === 'tool_selection') {
            // Hard 13: tools list comes directly from snapshot.tool_names — no frontend filtering
            if (d.tools?.length) {
                html += `<div class="detail-section-title">Selected (${d.tools.length})</div>`;
                html += d.tools.map(t => `<div class="detail-tool-row">✓ <code>${this._esc(t)}</code></div>`).join('');
            } else if (d.status === 'completed') {
                html += `<div class="detail-warn">⚠ Fallback used — full capability tools passed to Worker</div>`;
            }
        }

        else if (stage === 'worker') {
            if (d.status === 'running') {
                html += `<div class="detail-row"><span class="detail-key">Status</span><span class="detail-val">Running…</span></div>`;
            } else if (d.status === 'completed') {
                html += `<div class="detail-row"><span class="detail-key">Status</span><span class="detail-val">Completed</span></div>`;
            } else if (d.status === 'skipped') {
                html += `<div class="detail-row"><span class="detail-key">Status</span><span class="detail-val">Skipped (direct response)</span></div>`;
            }
        }

        // MCP tool calls
        else if (stage.startsWith('mcp__')) {
            if (d._tool_name) {
                stageEntry.labelEl.textContent = `MCP: ${d._tool_name}`;
            }
            const approvalLabel = { auto: 'Auto mode', approved: 'Approved by you' }[d._approval];
            if (approvalLabel) {
                html += `<div class="detail-row"><span class="detail-key">Approval</span><span class="detail-val">${approvalLabel}</span></div>`;
            }
            if (d._args && Object.keys(d._args).length > 0) {
                html += `<div class="detail-section-title">Arguments</div>`;
                html += `<pre class="detail-pre">${this._esc(JSON.stringify(d._args, null, 2))}</pre>`;
            }
            if (d._result !== undefined) {
                const resultStr = typeof d._result === 'object'
                    ? JSON.stringify(d._result, null, 2)
                    : String(d._result);
                // Truncate large results
                const truncated = resultStr.length > 800 ? resultStr.slice(0, 800) + '\n… (truncated)' : resultStr;
                html += `<div class="detail-section-title">Result</div>`;
                html += `<pre class="detail-pre">${this._esc(truncated)}</pre>`;
            }
            if (d._error) {
                html += `<div class="detail-error">⚠ ${this._esc(d._error)}</div>`;
            }
        }

        stageEntry.detailsEl.innerHTML = html;
    }

    // Hard 12: Mark all listed stages as skipped (e.g. when Router fails → fallback)
    _markRemainingSkipped(pipeline, stageNames) {
        if (!pipeline) return;
        for (const s of stageNames) {
            if (!pipeline.stages[s]) {
                this._updatePipelineStage(pipeline, { stage: s, status: 'skipped' });
            }
        }
    }

    // Hard 12: On fatal request_error, mark any in-progress stages failed
    _markPipelineErrored(pipeline, errorMsg) {
        if (!pipeline) return;
        for (const [name, entry] of Object.entries(pipeline.stages)) {
            if (entry.iconEl.className.includes('running') || entry.iconEl.className.includes('pending')) {
                entry.iconEl.textContent = '⚠';
                entry.iconEl.className = 'stage-icon failed';
                entry.statusEl.textContent = 'failed';
                if (errorMsg) {
                    const errDiv = document.createElement('div');
                    errDiv.className = 'detail-error';
                    errDiv.textContent = `⚠ ${errorMsg}`;
                    entry.detailsEl.appendChild(errDiv);
                }
            }
        }
    }

    _esc(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    _scrollToBottom() {
        setTimeout(() => {
            this.conversationContainer.scrollTop = this.conversationContainer.scrollHeight;
        }, 0);
    }

    // =========================================================================
    // Conversation rendering
    // Hard 11: Pipeline node is a live DOM element stored in memory —
    //          renderConversation() re-inserts it without losing stage references.
    // =========================================================================

    renderConversation() {
        const messages = appState.getMessages();
        const isEmpty = messages.length === 0;

        // Detach pipeline node before wiping innerHTML (preserve stage references)
        const pipelineNode = this.currentPipeline ? this.currentPipeline.node : null;
        if (pipelineNode && pipelineNode.parentNode) {
            pipelineNode.parentNode.removeChild(pipelineNode);
        }

        if (isEmpty) {
            this.conversationContainer.innerHTML = `
                <div class="empty-state">
                    <div class="empty-state-icon">
                        <svg viewBox="0 0 60 60">
                            <circle cx="30" cy="30" r="28" fill="none" stroke="currentColor" stroke-width="1.5" opacity="0.3"/>
                            <circle cx="30" cy="30" r="18" fill="none" stroke="currentColor" stroke-width="1" opacity="0.2"/>
                            <circle cx="30" cy="30" r="8" fill="currentColor" opacity="0.15"/>
                        </svg>
                    </div>
                    <h2>Welcome to Jarvis</h2>
                    <p>Your personal AI assistant, powered by advanced tools and reasoning.</p>
                    <div class="suggestion-cards">
                        <button class="suggestion-card" data-suggestion="research">
                            <span class="suggestion-icon">🔍</span>
                            <span class="suggestion-text">Research something</span>
                        </button>
                        <button class="suggestion-card" data-suggestion="compare">
                            <span class="suggestion-icon">⚖️</span>
                            <span class="suggestion-text">Compare products</span>
                        </button>
                        <button class="suggestion-card" data-suggestion="files">
                            <span class="suggestion-icon">📁</span>
                            <span class="suggestion-text">Manage my files</span>
                        </button>
                        <button class="suggestion-card" data-suggestion="message">
                            <span class="suggestion-icon">💬</span>
                            <span class="suggestion-text">Send a message</span>
                        </button>
                    </div>
                </div>
            `;
            this.setupSuggestionListeners();
            return;
        }

        // Render all messages
        this.conversationContainer.innerHTML = messages
            .map((msg) => this.createMessageElement(msg))
            .join('');

        // Re-insert live pipeline node before the last assistant message
        if (pipelineNode) {
            const assistantEls = this.conversationContainer.querySelectorAll('.message.assistant');
            if (assistantEls.length > 0) {
                const last = assistantEls[assistantEls.length - 1];
                last.parentNode.insertBefore(pipelineNode, last);
            } else {
                this.conversationContainer.appendChild(pipelineNode);
            }
        }

        this._scrollToBottom();
    }

    createMessageElement(message) {
        const isUser = message.role === 'user';
        const avatar = isUser ? 'You' : 'J';
        const time = this.formatTime(message.timestamp);
        const formattedContent = this.formatContent(message.content);
        this.seenMessages ??= new Set();
        const enter = this.seenMessages.has(message) ? '' : ' enter';
        this.seenMessages.add(message);

        return `
            <div class="message ${message.role}${enter}">
                <div class="message-avatar">${avatar}</div>
                <div class="message-content">
                    <div class="message-bubble">
                        <div class="message-text">${formattedContent}</div>
                    </div>
                    <div class="message-time">${time}</div>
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