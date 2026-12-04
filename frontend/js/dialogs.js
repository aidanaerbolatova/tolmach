// Dialogs: settings, hosts, SSH import, snippets and the command palette.

import { json } from './api.js';
import { $, ask, dropdown, field, fire, guard, h, hostOf, modal, state, toast } from './ui.js';

const select = dropdown;

// --- settings -----------------------------------------------------------------

export function openSettings() {
  const s = state.settings;
  const inputs = {
    ai_language: h('input', { value: s.ai_language }),
    theme: select(s.theme, [['system', 'Follow macOS'], ['dark', 'Dark'], ['light', 'Light']]),
    font_size: h('input', { type: 'number', min: 8, max: 32, value: s.font_size }),
    font_family: h('input', { value: s.font_family }),
    scrollback: h('input', { type: 'number', min: 100, max: 200000, value: s.scrollback }),
    command_timeout: h('input', { type: 'number', min: 5, max: 3600, value: s.command_timeout }),
    shell_integration: h('input', { type: 'checkbox', checked: s.shell_integration }),
    gemini_model: h('input', { value: s.gemini_model, list: 'gemini-models', placeholder: 'press "Load models" or type an id' }),
    redaction_patterns: h('textarea', { value: s.redaction_patterns.join('\n'), placeholder: 'one regular expression per line' }),
    prices: h('textarea', { value: JSON.stringify(s.prices, null, 2) }),
  };
  const models = h('datalist', { id: 'gemini-models' });
  const loadModels = guard(async () => {
    const list = await json('GET', '/api/providers/gemini/models');
    models.replaceChildren(...list.map((m) => h('option', { value: m.id }, m.label)));
    toast(list.length ? `${list.length} models loaded — pick one from the list` : 'Save a Gemini key first');
  });

  const keyRow = (name, label) => {
    const status = h('span', { class: 'status' });
    const input = h('input', { type: 'password', placeholder: 'paste a key', autocomplete: 'off' });
    const paint = () => { status.textContent = state.providers[name]?.has_key ? '✓ key saved in Keychain' : 'no key'; };
    const save = guard(async () => {
      if (!input.value.trim()) return;
      await json('PUT', `/api/providers/${name}/key`, { key: input.value.trim() });
      input.value = '';
      state.providers = await json('GET', '/api/providers');
      paint();
    });
    const remove = guard(async () => {
      await json('DELETE', `/api/providers/${name}/key`);
      state.providers = await json('GET', '/api/providers');
      paint();
    });
    // Enter here saves the key, not the whole settings window.
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.stopPropagation(); save(); } });
    paint();
    return field(label, h('div', { class: 'row' }, input, h('button', { onclick: save }, 'Save'),
      h('button', { onclick: remove }, 'Remove'), status));
  };

  const save = guard(async () => {
    let prices;
    try { prices = JSON.parse(inputs.prices.value); } catch { toast('Prices must be valid JSON', true); return false; }
    state.settings = await json('PATCH', '/api/settings', {
      ai_language: inputs.ai_language.value.trim() || 'Russian',
      theme: inputs.theme.value,
      font_size: Number(inputs.font_size.value) || 13,
      font_family: inputs.font_family.value.trim() || 'Menlo, monospace',
      scrollback: Number(inputs.scrollback.value) || 10000,
      command_timeout: Number(inputs.command_timeout.value) || 60,
      shell_integration: inputs.shell_integration.checked,
      gemini_model: inputs.gemini_model.value.trim(),
      redaction_patterns: inputs.redaction_patterns.value.split('\n').map((l) => l.trim()).filter(Boolean),
      prices,
    });
    fire('settings-changed');
    return true;
  });

  modal('Settings', [
    h('h3', null, 'Assistant'),
    keyRow('anthropic', 'Anthropic API key (Claude)'),
    keyRow('gemini', 'Google AI API key (Gemini)'),
    field('Gemini model', h('div', { class: 'row' }, inputs.gemini_model, models, h('button', { onclick: loadModels }, 'Load models'))),
    field('Answer language', inputs.ai_language),
    field('Ask what to do when a command runs longer than (seconds)', inputs.command_timeout),
    h('div', { class: 'hint' }, 'Keys are stored in the macOS Keychain. Terminal output is sent to the provider you '
      + 'choose; secrets are masked first, but masking is a safety net, not a guarantee.'),
    h('h3', null, 'Terminal'),
    h('div', { class: 'row' }, field('Theme', inputs.theme), field('Font size', inputs.font_size), field('Scrollback lines', inputs.scrollback)),
    field('Font', inputs.font_family),
    h('label', { class: 'row' }, inputs.shell_integration, 'Shell integration (command blocks in local zsh; applies to new sessions)'),
    h('h3', null, 'Privacy'),
    field('Extra patterns to mask before sending', inputs.redaction_patterns),
    h('h3', null, 'Prices (USD per million tokens: [input, output])'),
    field('Used for the cost estimate', inputs.prices),
  ], [['Cancel'], ['Save', async () => (await save()) === true, 'primary']], { wide: true });  // stay open on error
}

// --- hosts --------------------------------------------------------------------

export function openHost(host = null) {
  const local = host?.kind === 'local';
  const name = h('input', { value: host?.name || '', placeholder: 'prod-api' });
  const target = h('input', { value: host?.ssh_target || '', placeholder: 'alias from ~/.ssh/config or user@host' });
  const env = select(host?.env_label || '', [['', 'none'], ['dev', 'dev'], ['staging', 'staging'], ['prod', 'prod']]);
  const policy = select(host?.ai_policy || '', [
    ...(host ? [] : [['', 'default (ask on prod, auto otherwise)']]),
    ['auto', 'auto — send output of commands I run from the panel'],
    ['ask', 'ask — show me the output before it is sent'],
    ['off', 'off — no assistant on this host'],
  ]);
  const notes = h('textarea', { value: host?.notes || '' });
  const key = h('input', { value: host?.identity_file || '', placeholder: '~/.ssh/id_ed25519 — leave empty to use ~/.ssh/config or the agent' });
  const port = h('input', { type: 'number', min: 1, max: 65535, value: host?.port || '', placeholder: '22' });
  const save = guard(async () => {
    const body = {
      name: name.value.trim(), kind: host?.kind || 'ssh', ssh_target: local ? null : target.value.trim(),
      env_label: env.value || null, ai_policy: policy.value || null, notes: notes.value,
      identity_file: local ? null : key.value.trim() || null, port: local || !port.value ? null : Number(port.value),
    };
    if (!body.name) { toast('Give the host a name', true); return false; }
    if (host) await json('PATCH', `/api/hosts/${host.id}`, body);
    else await json('POST', '/api/hosts', body);
    fire('reload');
    return true;
  });
  modal(host ? `Edit ${host.name}` : 'New SSH host', [
    field('Name', name),
    local ? null : h('div', { class: 'row' }, field('SSH target', target), h('div', { style: 'width:110px' }, field('Port', port))),
    local ? null : field('Private key file (optional)', key),
    h('div', { class: 'row' }, field('Environment', env), field('AI policy', policy)),
    field('Notes', notes),
    local ? null : h('div', { class: 'hint' }, 'Only the path to the key is saved; the key itself is never read or copied. '
      + 'If the key has a passphrase, ssh asks for it in the terminal — or add it once with "ssh-add --apple-use-keychain <key>". '
      + 'If connections drop when idle, add "ServerAliveInterval 30" for this host in ~/.ssh/config.'),
  ], [['Cancel'], ['Save', async () => (await save()) === true, 'primary']]);  // stay open on error
}

export const openImport = guard(async () => {
  const hosts = await json('GET', '/api/ssh-config');
  if (!hosts.length) { toast('No hosts found in ~/.ssh/config'); return; }
  const boxes = hosts.map((host) => ({ host, box: h('input', { type: 'checkbox', checked: !host.known, disabled: host.known }) }));
  const run = guard(async () => {
    for (const { host, box } of boxes) {
      if (box.checked && !box.disabled) {
        await json('POST', '/api/hosts', { name: host.alias, kind: 'ssh', ssh_target: host.alias });
      }
    }
    fire('reload');
  });
  modal('Import from ~/.ssh/config', boxes.map(({ host, box }) => h('label', { class: 'list-item' }, box,
    h('span', { class: 'grow' }, host.alias),
    h('small', null, host.known ? 'already added' : [host.user, host.hostname].filter(Boolean).join('@')))),
  [['Cancel'], ['Import', run, 'primary']]);
});

// --- snippets -----------------------------------------------------------------

export async function insertSnippet(snippet) {
  let text = snippet.template;
  const names = [...new Set([...text.matchAll(/\{\{\s*(\w+)\s*\}\}/g)].map((m) => m[1]))];
  for (const name of names) {
    const value = await ask(snippet.name, name);
    if (value == null) return;
    text = text.replaceAll(new RegExp(`\\{\\{\\s*${name}\\s*\\}\\}`, 'g'), value);
  }
  fire('type', text);
}

export function openSnippets(prefill = '') {
  const list = h('div');
  const name = h('input', { placeholder: 'name' });
  const template = h('textarea', { value: prefill, placeholder: 'ss -tlnp | grep {{port}}' });
  const description = h('input', { placeholder: 'what it is for (optional)' });
  let close = () => {};
  const paint = () => list.replaceChildren(...state.snippets.map((snippet) => h('div', {
    class: 'list-item', title: snippet.description || '',
    onclick: () => { close(); insertSnippet(snippet); },
  },
  h('span', { class: 'grow' }, snippet.name), h('small', { class: 'grow' }, snippet.template),
  h('button', {
    onclick: guard(async (event) => {
      event.stopPropagation();
      await json('DELETE', `/api/snippets/${snippet.id}`);
      state.snippets = state.snippets.filter((item) => item.id !== snippet.id);
      paint();
    }),
  }, '✕'))), state.snippets.length ? '' : h('div', { class: 'hint' }, 'No snippets yet.'));
  const addSnippet = guard(async () => {
    if (!name.value.trim() || !template.value.trim()) { toast('Name and command are required', true); return false; }
    state.snippets.push(await json('POST', '/api/snippets', {
      name: name.value.trim(), template: template.value.trim(), description: description.value.trim() || null,
    }));
    name.value = ''; template.value = ''; description.value = '';
    paint();
    return false;
  });
  paint();
  close = modal('Snippets', [
    list, h('h3', null, 'New snippet'), field('Name', name),
    field('Command — use {{name}} for a value to fill in', template), field('Description', description),
  ], [['Close'], ['Add', async () => { await addSnippet(); return false; }, 'primary']]);  // stays open
  if (prefill) name.focus();
}

// --- command palette (⌘K) -----------------------------------------------------

export function openPalette(actions) {
  const items = [
    ...state.sessions.filter((s) => !s.archived).map((s) => ({
      label: s.title, hint: `${s.status === 'live' ? 'live' : 'history'} · ${hostOf(s)?.name || ''}`, run: () => fire('activate', s.id),
    })),
    ...state.hosts.map((host) => ({ label: `New session: ${host.name}`, hint: host.ssh_target || 'local', run: () => fire('new-session', { hostId: host.id }) })),
    ...state.snippets.map((snippet) => ({ label: `Snippet: ${snippet.name}`, hint: snippet.template, run: () => insertSnippet(snippet) })),
    ...actions,
  ];
  let shown = items;
  let index = 0;
  const input = h('input', { placeholder: 'Type to search sessions, hosts, snippets, actions…' });
  const list = h('div', { class: 'items' });
  const close = () => backdrop.remove();
  const pick = (item) => { close(); item?.run(); };
  const paint = () => {
    list.replaceChildren(...shown.slice(0, 50).map((item, i) => h('div', {
      class: `list-item${i === index ? ' sel' : ''}`, onclick: () => pick(item),
    }, h('span', { class: 'grow' }, item.label), h('small', null, (item.hint || '').slice(0, 50)))));
    list.children[index]?.scrollIntoView({ block: 'nearest' });
  };
  input.addEventListener('input', () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    shown = items.filter((item) => words.every((w) => `${item.label} ${item.hint || ''}`.toLowerCase().includes(w)));
    index = 0;
    paint();
  });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown') index = Math.min(index + 1, shown.length - 1);
    else if (event.key === 'ArrowUp') index = Math.max(index - 1, 0);
    else if (event.key === 'Enter') { pick(shown[index]); return; }
    else if (event.key === 'Escape') { close(); fire('focus-terminal'); return; }
    else return;
    event.preventDefault();
    paint();
  });
  const backdrop = h('div', { class: 'backdrop', onmousedown: (e) => { if (e.target === backdrop) close(); } },
    h('div', { class: 'modal palette' }, input, list));
  $('#overlay-root').append(backdrop);
  paint();
  input.focus();
}
