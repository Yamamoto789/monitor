import { htmlNodes, $ } from './elements.js';
const THEME_STORAGE_KEY = 'options-intelligence-theme';
const THEME_LABELS = { system: '跟隨系統', light: '白天模式', dark: '黑夜模式' };
const THEME_QUERY = window.matchMedia('(prefers-color-scheme: dark)');
function storedTheme() {
    try {
        const value = localStorage.getItem(THEME_STORAGE_KEY);
        return ['system', 'light', 'dark'].includes(value ?? '') ? value : 'system';
    }
    catch (_error) {
        return 'system';
    }
}
function updateThemeColor() {
    requestAnimationFrame(() => {
        const meta = document.querySelector('meta[name="theme-color"]'), color = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
        if (meta && color)
            meta.setAttribute('content', color);
    });
}
function applyTheme(choice, { persist = false, announce = false } = {}) {
    const selected = ['system', 'light', 'dark'].includes(choice) ? choice : 'system', root = document.documentElement;
    if (selected === 'system')
        root.removeAttribute('data-theme');
    else
        root.setAttribute('data-theme', selected);
    htmlNodes('[data-theme-choice]').forEach((button) => button.setAttribute('aria-pressed', String(button.dataset.themeChoice === selected)));
    if (persist)
        try {
            localStorage.setItem(THEME_STORAGE_KEY, selected);
        }
        catch (_error) { }
    updateThemeColor();
    if (announce) {
        const status = $('theme-announcement');
        if (status)
            status.textContent = `已切換為 ${THEME_LABELS[selected]}`;
    }
}
function initTheme() {
    applyTheme(storedTheme());
    htmlNodes('[data-theme-choice]').forEach((button) => button.addEventListener('click', () => applyTheme(button.dataset.themeChoice, { persist: true, announce: true })));
    const sync = () => {
        if (!document.documentElement.hasAttribute('data-theme'))
            updateThemeColor();
    };
    if (THEME_QUERY.addEventListener)
        THEME_QUERY.addEventListener('change', sync);
    else
        THEME_QUERY.addListener(sync);
}
export { initTheme };
