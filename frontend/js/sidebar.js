// Left panel: hosts with their sessions, and search across all history.

import { json } from './api.js';
import { $, confirmBox, fire, guard, h, menu, relativeTime, state } from './ui.js';

let showArchived = false;

export function renderSidebar() {
  const list = $('#session-list');
  list.replaceChildren();
  for (const host of state.hosts) {
    const sessions = state.sessions.filter((s) => s.host_id === host.id && (showArchived || !s.archived));
    list.append(h('div', {
      class: `host-row${host.env_label === 'prod' ? ' prod' : ''}`,
      oncontextmenu: (e) => hostMenu(e, host),
    },
    h('span', { class: 'name', title: host.ssh_target || 'this Mac' }, host.name),
    host.env_label ? h('span', { class: `badge ${host.env_label}` }, host.env_label) : null,
    h('button', { title: 'New session', onclick: () => fire('new-session', { hostId: host.id }) }, '+')));
    for (const session of sessions) list.append(sessionRow(session));
  }
  if (state.sessions.some((s) => s.archived)) {
    list.append(h('div', { class: 'hint', style: 'cursor:pointer', onclick: () => { showArchived = !showArchived; renderSidebar(); } },
      showArchived ? 'Hide archived' : 'Show archived'));
  }
}

function sessionRow(session) {
  const title = h('span', { class: 'title', title: session.title }, `${session.pinned ? '★ ' : ''}${session.title}`);
  const row = h('div', {
    'data-id': session.id,
    class: `session-row${session.id === state.activeId ? ' active' : ''}`,
    onclick: () => { if (!row.classList.contains('editing')) fire('activate', session.id); },
    ondblclick: (e) => { e.preventDefault(); rename(); },
    oncontextmenu: (e) => sessionMenu(e, session),
  },
  h('span', { class: `dot${session.status === 'live' ? ' live' : ''}` }),
  title,
  h('span', { class: 'when' }, relativeTime(session.last_active_at)),
  h('button', { class: 'edit', title: 'Rename', onclick: (e) => { e.stopPropagation(); rename(); } }, '✎'));

  // Rename in place: Enter or clicking away saves, Escape cancels.
  function rename() {
    if (row.classList.contains('editing')) return;
    row.classList.add('editing');
    const input = h('input', { class: 'title-input', value: session.title, maxlength: 120 });
    let finished = false;
    const finish = guard(async (save) => {
      if (finished) return;
      finished = true;
      const value = input.value.trim();
      if (save && value && value !== session.title) {
        await json('PATCH', `/api/sessions/${session.id}`, { title: value });
      }
      fire('reload');
    });
    input.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') finish(true);
      else if (e.key === 'Escape') finish(false);
    });
    input.addEventListener('blur', () => finish(true));
    input.addEventListener('click', (e) => e.stopPropagation());
    input.addEventListener('dblclick', (e) => e.stopPropagation());
    title.replaceWith(input);
    input.focus();
    input.select();
  }
  row.rename = rename;
  return row;
}

function hostMenu(event, host) {
  const items = [
    ['New session', () => fire('new-session', { hostId: host.id })],
    ['New private session', () => fire('new-session', { hostId: host.id, record: false })],
  ];
  if (host.kind === 'ssh') {
    items.push(null, ['Edit host…', () => fire('edit-host', host)], ['Delete host', guard(async () => {
      if (!await confirmBox('Delete host', `Delete "${host.name}" and all of its sessions?`)) return;
      await json('DELETE', `/api/hosts/${host.id}`);
      fire('reload');
    }), 'danger']);
  } else {
    items.push(null, ['Edit AI policy…', () => fire('edit-host', host)]);
  }
  menu(event, items);
}

function sessionMenu(event, session) {
  const patch = (values) => guard(async () => {
    await json('PATCH', `/api/sessions/${session.id}`, values);
    fire('reload');
  })();
  const items = [
    ['Rename', () => [...document.querySelectorAll('.session-row')].find((r) => r.dataset.id === session.id)?.rename()],
    [session.pinned ? 'Unpin' : 'Pin', () => patch({ pinned: !session.pinned })],
    [session.archived ? 'Unarchive' : 'Archive', () => patch({ archived: !session.archived })],
    null,
  ];
  if (session.status === 'live') items.push(['Close session', () => fire('close-session', session.id)]);
  else items.push(['Resume', () => fire('resume', session.id)]);
  items.push(['Delete…', guard(async () => {
    if (!await confirmBox('Delete session', `Delete "${session.title}" with its history? This cannot be undone.`)) return;
    await json('DELETE', `/api/sessions/${session.id}`);
    fire('session-deleted', session.id);
  }), 'danger']);
  menu(event, items);
}

// --- search ---------------------------------------------------------------

const KIND = { command: 'command', output: 'output', message: 'chat' };

export function initSearch() {
  const input = $('#search');
  let timer;
  const run = guard(async () => {
    const query = input.value.trim();
    if (!query) { renderSidebar(); return; }
    const hits = await json('GET', `/api/search?q=${encodeURIComponent(query)}`);
    const list = $('#session-list');
    list.replaceChildren(...hits.map((hit) => h('div', {
      class: 'search-hit', onclick: () => fire('activate', hit.session_id),
    },
    h('div', null, hit.title, ' ', h('span', { class: 'badge' }, KIND[hit.kind] || hit.kind)),
    h('div', { class: 'snip' }, hit.snippet))));
    if (!hits.length) list.append(h('div', { class: 'hint' }, 'Nothing found.'));
  });
  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(run, 200); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { input.value = ''; renderSidebar(); fire('focus-terminal'); }
  });
}
