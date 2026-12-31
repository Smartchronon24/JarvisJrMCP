/* Runs before the page is drawn, so there is no flash of the wrong theme.
   Choices are kept in this browser only. */
(function () {
    'use strict';
    const root = document.documentElement;
    const read = (key, fallback) => { try { return localStorage.getItem(key) || fallback; } catch { return fallback; } };
    const dark = window.matchMedia('(prefers-color-scheme: dark)');
    const apply = () => {
        const mode = read('jm-theme', 'system');
        root.dataset.theme = mode === 'system' ? (dark.matches ? 'dark' : 'light') : mode;
        root.dataset.accent = read('jm-accent', 'indigo');
        root.dataset.motion = read('jm-motion', 'on');
    };
    apply();
    dark.addEventListener('change', apply);
    window.jmTheme = {
        get: (key) => read(`jm-${key}`, { theme: 'system', accent: 'indigo', motion: 'on' }[key]),
        set(key, value) {
            try { localStorage.setItem(`jm-${key}`, value); } catch { /* private mode: it lasts until the page closes */ }
            apply();
        },
    };
})();
