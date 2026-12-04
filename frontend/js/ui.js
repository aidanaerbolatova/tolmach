// Shared state, a tiny event bus and DOM helpers used by every module.

export const state = {
  hosts: [], sessions: [], snippets: [], settings: {}, providers: {},
  activeId: null,
};

const listeners = {};
export function on(event, handler) { (listeners[event] ||= []).push(handler); }
export function fire(event, data) { (listeners[event] || []).forEach((handler) => handler(data)); }

export const $ = (selector) => document.querySelector(selector);
const overlays = () => $('#overlay-root');

// h('button', {class: 'primary', onclick: fn}, 'Save'). Strings become text
// nodes, never HTML, so untrusted text cannot inject markup.
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key === 'class') el.className = value;
    else if (key === 'value') el.value = value;
    else if (key === 'checked') el.checked = value;
    else el.setAttribute(key, value === true ? '' : value);
  }
  return el;
}

export function toast(message, isError = false) {
  const el = h('div', { class: `toast${isError ? ' error' : ''}` }, message);
  overlays().append(el);
  setTimeout(() => el.remove(), isError ? 5000 : 2200);
}

// Wraps an async action so a failure shows up instead of vanishing.
export function guard(action) {
  return async (...args) => {
    try { return await action(...args); } catch (error) { toast(error.message || String(error), true); }
  };
}

export function closeMenus() { document.querySelectorAll('.menu').forEach((m) => m.remove()); }

// items: [label, handler, 'danger'?] or null for a separator.
export function menu(event, items) {
  event.preventDefault();
  event.stopPropagation();
  closeMenus();
  const el = h('div', { class: 'menu' }, items.map((item) => item
    ? h('div', { class: item[2] || '', onclick: () => { closeMenus(); item[1](); } }, item[0])
    : h('hr')));
  overlays().append(el);
  const { innerWidth, innerHeight } = window;
  el.style.left = `${Math.min(event.clientX, innerWidth - el.offsetWidth - 6)}px`;
  el.style.top = `${Math.min(event.clientY, innerHeight - el.offsetHeight - 6)}px`;
}
document.addEventListener('click', closeMenus);

// buttons: [label, handler, class?]. A handler returning false keeps it open.
export function modal(title, content, buttons = [], { wide = false } = {}) {
  const close = () => { backdrop.remove(); fire('focus-terminal'); };
  const foot = h('div', { class: 'foot' }, buttons.map(([label, handler, cls]) => h('button', {
    class: cls || '',
    onclick: async () => { if ((await handler?.()) !== false) close(); },
  }, label)));
  const box = h('div', { class: `modal${wide ? ' wide' : ''}` },
    h('h2', null, title), h('div', { class: 'content' }, content), foot);
  const backdrop = h('div', { class: 'backdrop', onmousedown: (e) => { if (e.target === backdrop) close(); } }, box);
  backdrop.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { close(); return; }
    // Enter in a text field presses the main button, like submitting a form.
    // Not in a textarea (new line) and not while an IME is composing text.
    if (e.key === 'Enter' && !e.isComposing && e.target.tagName === 'INPUT' && e.target.type !== 'checkbox') {
      e.preventDefault();
      foot.querySelector('button.primary')?.click();
    }
  });
  overlays().append(backdrop);
  (box.querySelector('input, textarea, select') || box.querySelector('button'))?.focus();
  return close;
}

// A select drawn by us (the native one looks foreign in the app window).
// Behaves like <select>: has .value, calls onchange after a pick.
// options: [[value, label], ...]
export function dropdown(value, options, onchange) {
  const label = h('span', { class: 'dd-label' });
  const el = h('div', { class: 'dd', tabindex: 0, role: 'button' }, label, h('span', { class: 'chev' }, '⌄'));
  let current = value;
  let items = options;
  const paint = () => { label.textContent = (items.find(([id]) => id === current) || items[0] || ['', ''])[1]; };
  const open = (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeMenus();
    const list = h('div', { class: 'menu dd-menu' }, items.map(([id, text]) => h('div', {
      class: `opt${id === current ? ' sel' : ''}`,
      onclick: () => { closeMenus(); if (id !== current) { current = id; paint(); onchange?.(id); } },
    }, h('span', null, text), h('span', { class: 'check' }, id === current ? '✓' : ''))));
    overlays().append(list);
    const box = el.getBoundingClientRect();
    list.style.minWidth = `${box.width}px`;
    list.style.left = `${Math.max(6, Math.min(box.left, window.innerWidth - list.offsetWidth - 6))}px`;
    const below = box.bottom + 4;
    list.style.top = `${below + list.offsetHeight > window.innerHeight ? Math.max(6, box.top - list.offsetHeight - 4) : below}px`;
  };
  el.addEventListener('click', open);
  el.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') open(event); });
  Object.defineProperty(el, 'value', { get: () => current, set: (next) => { current = next; paint(); } });
  el.setOptions = (next, selected) => { items = next; current = selected; paint(); };
  paint();
  return el;
}

export function field(label, control) {
  return h('label', { class: 'field' }, h('span', null, label), control);
}

export function ask(title, label, value = '') {
  return new Promise((resolve) => {
    const input = h('input', { value });  // Enter presses OK (see modal)
    modal(title, field(label, input), [
      ['Cancel', () => resolve(null)],
      ['OK', () => resolve(input.value.trim()), 'primary'],
    ]);
    input.select();
  });
}

export function confirmBox(title, text, okLabel = 'Delete') {
  return new Promise((resolve) => {
    modal(title, h('div', null, text), [
      ['Cancel', () => resolve(false)],
      [okLabel, () => resolve(true), 'danger'],
    ]);
  });
}

export function relativeTime(iso) {
  const then = new Date(iso);
  const days = Math.floor((new Date().setHours(0, 0, 0, 0) - new Date(then).setHours(0, 0, 0, 0)) / 86400000);
  const time = then.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (days <= 0) return time;
  if (days === 1) return 'yesterday';
  if (days < 7) return then.toLocaleDateString([], { weekday: 'short' });
  return then.toLocaleDateString([], { day: 'numeric', month: 'short' });
}

export const hostOf = (session) => state.hosts.find((host) => host.id === session?.host_id);
export const activeSession = () => state.sessions.find((s) => s.id === state.activeId);
