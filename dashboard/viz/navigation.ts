import { htmlNodes, $, esc } from './elements.js';

interface DirectoryEntry {
  id: string;
  label: string;
}

const DIRECTORY_TABS: Record<string, DirectoryEntry & { icon: string }> = {
  leverage: { id: 'leverage', label: '資金流監控器', icon: '↗' },
  macro: { id: 'macro', label: '宏觀流動性', icon: '≋' },
};

let directoryQuery = '';

function directoryText(element: Element): string {
  const heading = element.querySelector('h2,h3');
  if (heading) {
    const copy = heading.cloneNode(true) as Element;
    copy.querySelectorAll('.indicator-help,[role="note"]').forEach((node) => node.remove());
    const text = copy.textContent!.replace(/\s+/g, ' ').trim();
    if (text) return text;
  }
  return '分析區塊';
}

function directoryEntries(tab: string): DirectoryEntry[] {
  const entries: DirectoryEntry[] = [];
  const articles = $(tab)?.querySelectorAll<HTMLElement>(':scope > .grid > article') || [];
  articles.forEach((element, index) => {
    if (
      !element ||
      element.hidden ||
      !element.getClientRects().length ||
      getComputedStyle(element).visibility === 'hidden'
    )
      return;
    const label = directoryText(element);
    if (!label || entries.some((item) => item.label === label)) return;
    if (!element.id) element.id = `directory-${tab}-${index + 1}`;
    element.dataset.directoryAnchor = 'true';
    entries.push({ id: element.id, label });
  });
  return entries;
}

function setDirectoryOpen(open: boolean) {
  const layout = document.querySelector('.dashboard-layout'),
    directory = $('directory'),
    backdrop = $('directory-backdrop');
  layout?.classList.toggle('directory-open', open);
  directory?.classList.toggle('is-open', open);
  backdrop?.classList.toggle('is-visible', open);
  $('directory-toggle')?.setAttribute('aria-expanded', String(open));
  if (open) $('directory-search')?.focus();
}

function renderDirectory() {
  const list = $('directory-list');
  if (!list) return;
  const active = document.querySelector('nav button[aria-selected="true"]')?.getAttribute('data-tab');
  const tab = DIRECTORY_TABS[active!] || DIRECTORY_TABS.leverage;
  const entries = directoryEntries(tab.id);
  const filtered = entries
    .filter((item) => !directoryQuery || item.label.toLowerCase().includes(directoryQuery.toLowerCase()))
    .slice(0, 12);
  const children = filtered
    .map(
      (item) =>
        `<button type="button" class="directory-child" data-directory-target="${esc(item.id)}">${esc(item.label)}</button>`,
    )
    .join('');
  list.innerHTML = /* HTML */ `<div class="directory-group" data-directory-group="${tab.id}">
    <button type="button" class="directory-tab" data-directory-tab="${tab.id}" aria-current="true">
      <span class="directory-tab-icon" aria-hidden="true">${tab.icon}</span><span>${esc(tab.label)}</span
      ><span class="directory-count">${filtered.length || ''}</span>
    </button>
    <div class="directory-children" data-directory-children="${tab.id}">
      ${children || '<span class="directory-empty">沒有符合的子項目</span>'}
    </div>
  </div>`;
  htmlNodes('[data-directory-tab]', list).forEach(
    (button) => (button.onclick = () => activateDashboardTab(button.dataset.directoryTab!)),
  );
  htmlNodes('[data-directory-target]', list).forEach(
    (button) =>
      (button.onclick = () => {
        const target = $(button.dataset.directoryTarget!);
        if (!target) return;
        target.scrollIntoView({ behavior: 'smooth', block: 'start' });
        htmlNodes('[data-directory-target]', list).forEach((node) =>
          node.setAttribute('aria-current', String(node === button)),
        );
        setDirectoryOpen(false);
      }),
  );
}

function activateDashboardTab(tab: string, { updateUrl = true } = {}) {
  const button = document.querySelector(`nav button[data-tab="${CSS.escape(tab)}"]`);
  if (!button) return;
  const nav = document.querySelector('nav'),
    navTop = nav?.offsetTop || 0;
  htmlNodes('nav button').forEach((node) => node.setAttribute('aria-selected', String(node === button)));
  htmlNodes('.dashboard-content > section').forEach((section) => (section.hidden = section.id !== tab));
  renderDirectory();
  document.dispatchEvent(new Event('monitor-tab'));
  if (window.scrollY > navTop) window.scrollTo({ top: navTop, behavior: 'instant' });
  setDirectoryOpen(false);
  if (updateUrl) {
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    history.pushState({ tab }, '', url);
  }
}

function initNavigation() {
  htmlNodes('nav button').forEach(
    (button) => (button.onclick = () => activateDashboardTab(button.dataset.tab!)),
  );
  window.addEventListener('popstate', () =>
    activateDashboardTab(
      (new URLSearchParams(location.search).get('tab') ||
        document.querySelector('nav button')?.getAttribute('data-tab'))!,
      { updateUrl: false },
    ),
  );
  const directorySearch = $('directory-search') as HTMLInputElement | null;
  directorySearch?.addEventListener('input', () => {
    directoryQuery = directorySearch.value.trim();
    renderDirectory();
    if (directoryQuery) htmlNodes('.directory-children').forEach((node) => (node.hidden = false));
  });
  const toggle = $('directory-toggle');
  toggle?.addEventListener('click', () => setDirectoryOpen(toggle.getAttribute('aria-expanded') !== 'true'));
  const dismiss = () => {
    setDirectoryOpen(false);
    toggle?.focus();
  };
  $('directory-close')?.addEventListener('click', dismiss);
  $('directory-backdrop')?.addEventListener('click', dismiss);
  window.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && toggle?.getAttribute('aria-expanded') === 'true') dismiss();
  });
  renderDirectory();
}

export { activateDashboardTab, initNavigation, renderDirectory };
