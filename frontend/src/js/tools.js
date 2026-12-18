/* filepath: c:\Navaneth\Study\JarvisMCP\frontend\src\js\tools.js */
/**
 * Tools Screen
 * Displays available MCP capabilities
 */

class ToolsScreen {
    constructor() {
        this.toolsGrid = document.getElementById('tools-grid');
        this.renderTools();

        appState.on('mcp_toggled', () => this.renderTools());
        appState.on('mcp_status_changed', () => this.renderTools());
    }

    renderTools() {
        const mcpServers = appState.mcpServers;

        // Redrawn while being read: keep open tool lists open, and the focus where it was.
        const open = new Set([...this.toolsGrid.querySelectorAll('.tool-details[open]')]
            .map((node) => node.closest('[data-server-id]').dataset.serverId));
        this.toolsGrid.innerHTML = mcpServers
            .map((server) => this.createToolCard(server))
            .join('');
        this.toolsGrid.querySelectorAll('[data-server-id]').forEach((card) => {
            if (open.has(card.dataset.serverId)) card.querySelector('.tool-details').open = true;
        });
    }

    createToolCard(server) {
        const enabled = appState.isMcpEnabled(server.id);
        const escape = (text) => String(text ?? '').replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);
        const tools = server.tools || [];
        const toolList = tools.length
            ? tools.map((t) => `<li>${escape(t)}</li>`).join('')
            : '<li class="tool-chip-empty">No tools reported.</li>';
        let state = !server.connected ? 'disconnected' : enabled ? '' : 'off';
        const problem = {
            invalid: 'Invalid settings',
            needs_confirmation: 'Needs confirmation',
            failed: 'Not running',
        }[server.managed?.status];
        let label = !server.connected
            ? problem || (server.error ? 'Failed to start' : 'Not connected')
            : enabled ? 'Connected' : 'Turned off';
        if (appState.dashboard) {
            const managed = server.managed;
            if (!enabled) [state, label] = ['off', 'Switched off'];
            else if (managed && !managed.builtin && !managed.coding_agents) [state, label] = ['off', 'Not shared'];
            else if (managed?.status === 'ready') label = 'Ready';
            else if (!managed || managed.status === 'switched_off' || (managed.status === 'failed' && !server.error)) {
                label = 'Checking…';
            }
        }
        const note = server.error || server.warning;

        return `
            <div class="tool-overview-card${server.connected ? '' : ' offline'}" data-server-id="${escape(server.id)}">
                <div class="tool-overview-header">
                    <span class="tool-overview-icon">${serverIcon(server.id)}</span>
                    <div class="tool-overview-info">
                        <h3>${escape(server.name)}</h3>
                        <p>${escape(server.description)}</p>
                    </div>
                    <span class="tool-status-badge ${state}">
                        <span class="status-dot"></span>${label}
                    </span>
                </div>
                ${note ? `<p class="tool-error-note">${escape(note)}</p>` : ''}
                <details class="tool-details">
                    <summary>
                        ${tools.length} tool${tools.length === 1 ? '' : 's'}
                        <span class="tool-details-caret">${icon('chevron')}</span>
                    </summary>
                    <ul class="tool-chip-list">${toolList}</ul>
                </details>
            </div>
        `;
    }
}

const toolsScreen = new ToolsScreen();