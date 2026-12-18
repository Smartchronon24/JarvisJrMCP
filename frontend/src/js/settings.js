/* filepath: c:\Navaneth\Study\JarvisMCP\frontend\src\js\settings.js */
/**
 * Settings Screen
 * User preferences, theme, and MCP toggles
 */

// Every role the backend routes separately. A role missing here can't be changed from the UI.
const LLM_ROLES = ['router', 'planner', 'worker', 'selector', 'default'];
const PROVIDER_LABELS = {
    ollama: 'Ollama (local)',
    openai: 'OpenAI',
    openrouter: 'OpenRouter',
    anthropic: 'Anthropic',
    gemini: 'Gemini',
};

class SettingsScreen {
    constructor() {
        this.jarvisNameInput = document.getElementById('jarvis-name');
        this.startupBehaviorSelect = document.getElementById('startup-behavior');
        this.densityRadios = document.querySelectorAll('.density-radio');
        this.themeRadios = document.querySelectorAll('.theme-radio');
        this.colorOptions = document.querySelectorAll('.color-option');
        this.animationsToggle = document.getElementById('animations-toggle');
        this.mcpTogglesContainer = document.getElementById('mcp-toggles');
        this.llmStatus = document.getElementById('llm-status');
        this.llmSaveButton = document.getElementById('llm-save-btn');
        this.llmDraft = { router: {}, planner: {}, worker: {} };
        this.llmProviders = {};

        this.setupEventListeners();
        this.setupToggleSwitches();
        this.renderMcpToggles();
        this.loadSettings();
        if (!appState.dashboard) this.loadLlmSettings();

        appState.on('mcp_status_changed', () => this.renderMcpToggles());
        appState.on('mcp_toggled', () => this.renderMcpToggles());
    }

    setupEventListeners() {
        this.jarvisNameInput.addEventListener('change', (e) => {
            appState.updateSetting('general', 'jarvisName', e.target.value);
        });

        this.startupBehaviorSelect.addEventListener('change', (e) => {
            appState.updateSetting('general', 'startupBehavior', e.target.value);
        });

        this.densityRadios.forEach((radio) => {
            radio.addEventListener('change', (e) => {
                if (e.target.checked) {
                    appState.updateSetting('general', 'density', e.target.value);
                    this.applyDensity(e.target.value);
                }
            });
        });

        this.themeRadios.forEach((radio) => {
            radio.addEventListener('change', (e) => {
                if (e.target.checked) {
                    appState.updateSetting('appearance', 'theme', e.target.value);
                    themeManager.applyTheme(e.target.value);
                }
            });
        });

        this.colorOptions.forEach((btn) => {
            btn.addEventListener('click', () => {
                const color = btn.dataset.color;
                this.colorOptions.forEach((b) => b.classList.remove('active'));
                btn.classList.add('active');
                appState.updateSetting('appearance', 'accentColor', color);
                themeManager.applyAccentColor(color);
            });
        });

        this.animationsToggle.addEventListener('change', (e) => {
            appState.updateSetting('appearance', 'animations', e.checked);
            this.applyAnimations(e.checked);
        });

        LLM_ROLES.forEach((role) => {
            const providerSelect = document.getElementById(`${role}-provider`);
            const modelSelect = document.getElementById(`${role}-model`);
            providerSelect.addEventListener('change', () => {
                this.llmDraft[role].provider = providerSelect.value;
                const fallback = this.llmProviders[providerSelect.value]?.default_model || '';
                this.loadLlmModels(role, providerSelect.value, fallback);
            });
            modelSelect.addEventListener('change', () => {
                this.llmDraft[role].model = modelSelect.value;
            });
        });
        this.llmSaveButton.addEventListener('click', () => this.saveLlmSettings());
    }

    async loadLlmSettings() {
        try {
            const response = await fetch('/api/settings/llm');
            if (!response.ok) throw new Error('Could not load LLM settings.');
            const data = await response.json();
            this.llmProviders = data.providers || {};
            LLM_ROLES.forEach((role) => {
                this.llmDraft[role] = { ...data[role] };
                this.renderLlmProviders(role);
                this.loadLlmModels(role, data[role].provider, data[role].model);
            });
            this.renderKeyStatuses();
        } catch (error) {
            this.setLlmStatus(error.message, true);
        }
    }

    renderLlmProviders(role) {
        const select = document.getElementById(`${role}-provider`);
        select.innerHTML = Object.keys(this.llmProviders).map((provider) => {
            const label = PROVIDER_LABELS[provider] || provider[0].toUpperCase() + provider.slice(1);
            return `<option value="${provider}">${label}</option>`;
        }).join('');
        select.value = this.llmDraft[role].provider;
    }

    async loadLlmModels(role, provider, selectedModel = '') {
        const select = document.getElementById(`${role}-model`);
        select.disabled = true;
        select.innerHTML = '<option>Loading models...</option>';
        try {
            this.modelLists ??= {};
            this.modelLists[provider] ??= fetch(`/api/settings/llm/models?provider=${encodeURIComponent(provider)}`)
                .then(async (response) => {
                    const data = await response.json();
                    if (!response.ok) throw new Error(data.error || 'Unable to retrieve models.');
                    return Array.isArray(data.models) ? data.models : [];
                });
            const models = [...await this.modelLists[provider]];
            if (selectedModel && !models.includes(selectedModel)) models.unshift(selectedModel);
            select.innerHTML = models.length
                ? models.map((model) => `<option value="${this.escapeHtml(model)}">${this.escapeHtml(model)}</option>`).join('')
                : '<option value="">No models found</option>';
            select.value = selectedModel || models[0] || '';
            this.llmDraft[role].model = select.value;
        } catch (error) {
            delete this.modelLists[provider];
            // No list yet (often no key yet). Keep a usable model so the key and model can be saved together.
            select.innerHTML = selectedModel
                ? `<option value="${this.escapeHtml(selectedModel)}">${this.escapeHtml(selectedModel)}</option>`
                : `<option value="">${this.escapeHtml(error.message)}</option>`;
            this.llmDraft[role].model = selectedModel;
            this.setLlmStatus(`${provider}: ${error.message}`, true);
        } finally {
            select.disabled = false;
        }
    }

    renderKeyStatuses() {
        Object.keys(this.llmProviders).filter((provider) => provider !== 'ollama').forEach((provider) => {
            const status = document.getElementById(`llm-key-status-${provider}`);
            if (status) status.textContent = this.llmProviders[provider].configured ? 'Configured' : 'Not configured';
        });
    }

    async saveLlmSettings() {
        this.llmSaveButton.disabled = true;
        this.setLlmStatus('Saving...');
        try {
            for (const role of LLM_ROLES) {
                if (!this.llmDraft[role].provider || !this.llmDraft[role].model) throw new Error(`${role} provider and model are required.`);
                const provider = this.llmDraft[role].provider;
                const providerInfo = this.llmProviders[provider];
                const keyInput = provider === 'ollama' ? null : document.getElementById(`llm-key-${provider}`);
                if (providerInfo?.requires_api_key && !providerInfo.configured && !keyInput?.value.trim()) {
                    throw new Error(`${provider[0].toUpperCase() + provider.slice(1)} API key is required before saving ${role}.`);
                }
            }
            for (const role of LLM_ROLES) {
                const response = await fetch(`/api/settings/llm/${role}`, {
                    method: 'PATCH', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(this.llmDraft[role]),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `Could not save ${role} settings.`);
            }
            for (const provider of ['gemini', 'anthropic', 'openai', 'openrouter']) {
                const input = document.getElementById(`llm-key-${provider}`);
                if (!input.value.trim()) continue;
                const response = await fetch(`/api/settings/keys/${provider}`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ key: input.value.trim() }),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `Could not save ${provider} key.`);
                input.value = '';
                this.llmProviders[provider].configured = true;
            }
            this.modelLists = {};
            this.renderKeyStatuses();
            this.setLlmStatus('Changes saved.');
            window.dispatchEvent(new Event('llm-settings-saved'));
        } catch (error) {
            this.setLlmStatus(error.message, true);
        } finally {
            this.llmSaveButton.disabled = false;
        }
    }

    setLlmStatus(message, isError = false) {
        this.llmStatus.textContent = message;
        this.llmStatus.classList.toggle('error', isError);
    }

    escapeHtml(value) {
        return String(value).replace(/[&<>'"]/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[character]));
    }

    loadSettings() {
        const settings = appState.getSettings();

        // General
        this.jarvisNameInput.value = settings.general.jarvisName;
        this.startupBehaviorSelect.value = settings.general.startupBehavior;

        this.densityRadios.forEach((radio) => {
            radio.checked = radio.value === settings.general.density;
        });

        // Appearance
        this.themeRadios.forEach((radio) => {
            radio.checked = radio.value === settings.appearance.theme;
        });

        this.colorOptions.forEach((btn) => {
            if (btn.dataset.color === settings.appearance.accentColor) {
                btn.classList.add('active');
            } else {
                btn.classList.remove('active');
            }
        });

        this.animationsToggle.checked = settings.appearance.animations;
    }

    renderMcpToggles() {
        const servers = appState.mcpServers;
        if (!servers.length) {
            this.mcpTogglesContainer.innerHTML = '<p class="settings-note">No MCP servers are configured.</p>';
            return;
        }

        this.mcpTogglesContainer.innerHTML = servers
            .map((server) => {
                const id = this.escapeHtml(server.id);
                const name = this.escapeHtml(server.name || server.id);
                const description = this.escapeHtml(server.description || 'MCP server');
                const connected = Boolean(server.connected);
                const enabled = connected && appState.isMcpEnabled(server.id);
                const toolCount = (server.tools || []).length;

                let state;
                let meta;
                if (!connected) {
                    state = server.error ? 'Failed' : 'Offline';
                    meta = server.error
                        ? `Failed to start: ${this.escapeHtml(server.error)}`
                        : 'Not connected, so Jarvis cannot use it. See the Tools page.';
                } else {
                    state = enabled ? 'On' : 'Off';
                    const tools = `${toolCount} tool${toolCount === 1 ? '' : 's'}`;
                    meta = enabled
                        ? `${tools} visible to Jarvis.`
                        : `${tools} hidden from Jarvis.`;
                    if (server.warning) {
                        meta += `<span class="mcp-toggle-warning">${this.escapeHtml(server.warning)}</span>`;
                    }
                }
                const itemClass = !connected ? `unavailable${server.error ? ' failed' : ''}` : enabled ? 'on' : 'off';
                const label = `${name}: ${connected ? (enabled ? 'on' : 'off') : 'not connected'}`;

                return `
                    <div class="mcp-toggle-item ${itemClass}">
                        <div class="mcp-toggle-info">
                            <h3>${name}<span class="mcp-state">${state}</span></h3>
                            <p>${description}</p>
                            <p class="mcp-toggle-meta">${meta}</p>
                        </div>
                        <button type="button" class="toggle-switch ${enabled ? 'active' : ''}"
                            role="switch" aria-checked="${enabled}" aria-label="${label}"
                            data-mcp-id="${id}" ${connected ? '' : 'disabled'}></button>
                    </div>
                `;
            })
            .join('');
    }

    setupToggleSwitches() {
        // One delegated handler: the list is re-rendered, the container is not.
        this.mcpTogglesContainer.addEventListener('click', (event) => {
            const toggle = event.target.closest('.toggle-switch');
            if (!toggle || toggle.disabled || toggle.getAttribute('aria-busy') === 'true') return;
            this.setMcpEnabled(toggle, toggle.getAttribute('aria-checked') !== 'true');
        });
    }

    async setMcpEnabled(toggle, enabled) {
        const mcpId = toggle.dataset.mcpId;
        const server = appState.mcpServers.find((s) => s.id === mcpId);
        const name = server ? server.name || server.id : mcpId;
        toggle.setAttribute('aria-busy', 'true');
        this.setMcpStatus('');

        // The backend decides; the switch changes only once it agrees.
        try {
            const res = await fetch('/api/settings/mcp', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ server_name: mcpId, enabled }),
            });
            const body = await res.json().catch(() => ({}));
            if (!res.ok) {
                throw new Error(body.error || `the server answered ${res.status}`);
            }
            Object.entries(body).forEach(([id, value]) => {
                if (typeof value === 'boolean' && id !== mcpId) appState.settings.mcp[id] = value;
            });
            appState.toggleMcp(mcpId, body[mcpId] ?? enabled);
            this.setMcpStatus(`${name} turned ${enabled ? 'on' : 'off'}. Applies to the next request.`);
        } catch (e) {
            console.warn(`[MCP Policy] Could not turn ${mcpId} ${enabled ? 'on' : 'off'}:`, e);
            this.setMcpStatus(`Could not turn ${name} ${enabled ? 'on' : 'off'}: ${e.message}`, true);
        }
        this.renderMcpToggles();
    }

    setMcpStatus(message, isError = false) {
        const status = document.getElementById('mcp-status');
        if (!status) return;
        status.textContent = message;
        status.classList.toggle('error', isError);
    }

    applyDensity(density) {
        document.body.setAttribute('data-density', density);
    }

    applyAnimations(enabled) {
        if (!enabled) {
            document.body.style.setProperty('--transition-fast', '0ms');
            document.body.style.setProperty('--transition-normal', '0ms');
            document.body.style.setProperty('--transition-slow', '0ms');
        } else {
            document.body.style.removeProperty('--transition-fast');
            document.body.style.removeProperty('--transition-normal');
            document.body.style.removeProperty('--transition-slow');
        }
    }
}

const settingsScreen = new SettingsScreen();