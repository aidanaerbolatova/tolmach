// Application wiring: start-up, switching sessions, the header and hotkeys.

import { json } from './api.js';
import { attach, initChat, openChat, renderModels } from './chat.js';
import { openHost, openImport, openPalette, openSettings, openSnippets } from './dialogs.js';
import { initSearch, renderSidebar } from './sidebar.js';
import { TermView, currentTheme } from './terminal.js';
import { $, activeSession, ask, fire, guard, hostOf, on, state, toast } from './ui.js';

const views = new Map(); // session id -> TermView
const activeView = () => views.get(state.activeId);

// --- sessions ----------------------------------------------------------------

async function reload() {
  const data = await json('GET', '/api/bootstrap');
  Object.assign(state, data);
  renderSidebar();
  renderHeader();
}

function activate(id) {
  const session = state.sessions.find((s) => s.id === id);
  if (!session) return;
  state.activeId = id;
  for (const view of views.values()) view.hide();
  let view = views.get(id);
  if (!view) { view = new TermView(session); views.set(id, view); }
  $('#empty').hidden = true;
  $('#terminals').hidden = false;
  view.show();
  renderSidebar();
  renderHeader();
  openChat(id);
}

function showEmpty() {
  state.activeId = null;
  $('#empty').hidden = false;
  $('#terminals').hidden = true;
  renderSidebar();
  renderHeader();
  openChat(null);
}

const newSession = guard(async ({ hostId, record = true } = {}) => {
  const host = hostId || state.hosts.find((h) => h.kind === 'local')?.id;
  // Start the shell at the size it will be shown at, so it does not redraw.
  const size = activeView()?.term || estimateSize();
  const session = await json('POST', '/api/sessions', { host_id: host, record, cols: size.cols, rows: size.rows });
  await reload();
  activate(session.id);
});

function estimateSize() {
  const box = $('#main').getBoundingClientRect();
  const font = state.settings.font_size || 13;
  return { cols: Math.floor((box.width - 12) / (font * 0.602)), rows: Math.floor((box.height - 46) / (font * 1.2)) };
}

const resume = guard(async (id) => {
  await json('POST', `/api/sessions/${id}/resume`);
  views.get(id)?.dispose();
  views.delete(id);
  await reload();
  activate(id);
});

function dropView(id) {
  views.get(id)?.dispose();
  views.delete(id);
  if (state.activeId === id) {
    const next = state.sessions.find((s) => s.id !== id && s.status === 'live');
    if (next) activate(next.id); else showEmpty();
  }
}

// --- header ------------------------------------------------------------------

function renderHeader() {
  const session = activeSession();
  const host = hostOf(session);
  const live = session?.status === 'live';
  $('#head-title').textContent = session ? session.title : 'Tolmach';
  $('#head-cwd').textContent = session ? (activeView()?.cwd || '') : '';
  const env = $('#head-env');
  env.hidden = !host?.env_label;
  env.textContent = host?.env_label || '';
  env.className = `badge ${host?.env_label || ''}`;
  $('#head-private').hidden = !session || !!session.record;
  $('#term-head').classList.toggle('prod', host?.env_label === 'prod');
  $('#btn-resume').hidden = !session || live;
  $('#btn-close').hidden = !live;
}

function applyTheme() {
  document.documentElement.dataset.theme = currentTheme();
  for (const view of views.values()) view.applySettings();
}

// --- panels ------------------------------------------------------------------

function toggle(side) {
  document.body.classList.toggle(`hide-${side}`);
  localStorage.setItem(`hide-${side}`, document.body.classList.contains(`hide-${side}`) ? '1' : '');
  activeView()?.refit();
}

function initResizers() {
  for (const bar of document.querySelectorAll('.resizer')) {
    const side = bar.dataset.side;
    const panel = $(`#${side}`);
    const saved = localStorage.getItem(`width-${side}`);
    if (saved) panel.style.width = `${saved}px`;
    bar.addEventListener('mousedown', (down) => {
      down.preventDefault();
      const start = panel.offsetWidth;
      const move = (e) => {
        const delta = side === 'sidebar' ? e.clientX - down.clientX : down.clientX - e.clientX;
        panel.style.width = `${Math.max(150, Math.min(start + delta, window.innerWidth * 0.6))}px`;
      };
      const up = () => {
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
        localStorage.setItem(`width-${side}`, panel.offsetWidth);
      };
      document.addEventListener('mousemove', move);
      document.addEventListener('mouseup', up);
    });
  }
  for (const side of ['sidebar', 'chat']) {
    if (localStorage.getItem(`hide-${side}`)) document.body.classList.add(`hide-${side}`);
  }
}

// --- find in terminal --------------------------------------------------------

function openFind() {
  $('#find-bar').hidden = false;
  $('#find-input').focus();
  $('#find-input').select();
}
function closeFind() {
  $('#find-bar').hidden = true;
  activeView()?.search.clearDecorations?.();
  activeView()?.term.focus();
}
function find(forward) {
  const query = $('#find-input').value;
  if (!query || !activeView()) return;
  if (forward) activeView().search.findNext(query); else activeView().search.findPrevious(query);
}

// --- hotkeys -----------------------------------------------------------------

const actions = () => [
  { label: 'New local session', hint: '⌘T', run: () => newSession() },
  { label: 'Add SSH host', run: () => openHost() },
  { label: 'Import hosts from ~/.ssh/config', run: () => openImport() },
  { label: 'Snippets', run: () => openSnippets() },
  { label: 'Settings', hint: '⌘,', run: openSettings },
  { label: 'Toggle assistant panel', hint: '⌘I', run: () => toggle('chat') },
  { label: 'Toggle sidebar', hint: '⌘B', run: () => toggle('sidebar') },
  { label: 'Find in terminal', hint: '⌘F', run: openFind },
  { label: 'Search all sessions', hint: '⇧⌘F', run: () => { document.body.classList.remove('hide-sidebar'); $('#search').focus(); } },
  { label: 'Close current session', hint: '⌘W', run: closeCurrent },
];

function closeCurrent() {
  const session = activeSession();
  if (session?.status === 'live') json('POST', `/api/sessions/${session.id}/close`).catch(() => {});
  else if (session) dropView(session.id);
}

function onKey(event) {
  if (!event.metaKey || event.ctrlKey || event.altKey) return;
  const key = event.key.toLowerCase();
  const map = {
    t: () => newSession(),
    k: () => openPalette(actions()),
    i: () => toggle('chat'),
    b: () => toggle('sidebar'),
    l: () => { document.body.classList.remove('hide-chat'); $('#chat-text').focus(); },
    w: closeCurrent,
    ',': openSettings,
    arrowup: () => activeView()?.jumpBlock(-1),
    arrowdown: () => activeView()?.jumpBlock(1),
    e: explainInput,
  };
  let handler = map[key];
  if (key === 'f') handler = event.shiftKey ? actions()[8].run : openFind;
  if (/^[1-9]$/.test(key)) {
    const live = state.sessions.filter((s) => s.status === 'live')[Number(key) - 1];
    handler = () => live && activate(live.id);
  }
  if (!handler) return; // ⌘C, ⌘V, ⌘A and the rest stay with the browser
  event.preventDefault();
  event.stopPropagation();
  handler();
}

// ⌘E: explain the selected text (a command you pasted, a line of output).
function explainInput() {
  const text = activeView()?.selection().trim();
  if (!text) { toast('Select a command or some output in the terminal first'); return; }
  attach({ kind: 'selection', text, label: text.slice(0, 40) });
  $('#chat-text').value = 'Explain what this means and what it does.';
}

// --- start-up ----------------------------------------------------------------

async function boot() {
  initResizers();
  initSearch();
  initChat();
  document.addEventListener('keydown', onKey, true);

  on('activate', activate);
  on('new-session', newSession);
  on('resume', resume);
  on('reload', guard(reload));
  on('header', renderHeader);
  on('edit-host', openHost);
  on('save-snippet', openSnippets);
  on('focus-terminal', () => activeView()?.term.focus());
  on('type', (text) => activeView()?.live ? activeView().type(text) : toast('Open a live session first', true));
  on('close-session', (id) => json('POST', `/api/sessions/${id}/close`).catch(() => {}));
  on('session-deleted', async (id) => { await reload(); dropView(id); });
  on('session-ended', guard(async (id) => {
    await reload();
    // Private and empty sessions are deleted when they end: nothing to show.
    if (!state.sessions.some((s) => s.id === id)) dropView(id);
  }));
  on('settings-changed', () => { applyTheme(); renderModels(); });
  on('attach-selection', () => {
    const text = activeView()?.selection().trim();
    if (!text) { toast('Select some text in the terminal first'); return; }
    attach({ kind: 'selection', text, label: text.slice(0, 40) });
  });

  $('#btn-new-host').onclick = () => openHost();
  $('#btn-import').onclick = () => openImport();
  $('#btn-snippets').onclick = () => openSnippets();
  $('#btn-settings').onclick = openSettings;
  $('#btn-ai').onclick = () => toggle('chat');
  $('#btn-close').onclick = closeCurrent;
  $('#btn-resume').onclick = () => resume(state.activeId);
  $('#btn-empty-new').onclick = () => newSession();
  $('#head-title').ondblclick = guard(async () => {
    const session = activeSession();
    if (!session) return;
    const title = await ask('Rename session', 'Title', session.title);
    if (title) { await json('PATCH', `/api/sessions/${session.id}`, { title }); await reload(); }
  });
  $('#find-next').onclick = () => find(true);
  $('#find-prev').onclick = () => find(false);
  $('#find-close').onclick = closeFind;
  $('#find-input').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') find(!event.shiftKey);
    if (event.key === 'Escape') closeFind();
  });
  matchMedia('(prefers-color-scheme: light)').addEventListener('change', applyTheme);

  await reload();
  applyTheme();
  // Like any terminal: opening the app gives you a shell right away. After a
  // window reload the shells are still alive on the server, so reattach.
  const live = state.sessions.find((s) => s.status === 'live');
  if (live) activate(live.id); else await newSession();
}

boot().catch((error) => {
  document.body.textContent = `Tolmach could not start: ${error.message}. If you opened this page directly, start the app again.`;
});
