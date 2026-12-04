// Right panel: the conversation with the assistant and its command cards.
// A command reaches the terminal only through a button click in a card.

import { api, json, socket } from './api.js';
import { $, activeSession, dropdown, fire, guard, h, hostOf, modal, on, state, toast } from './ui.js';

const RISK = { read_only: 'read only', modifies: 'changes state', destructive: 'destructive' };
const FINAL = {
  completed: '✓ ran', rejected: '✕ rejected', timeout: '⏱ sent before it finished', interrupted: '■ interrupted',
};

let ws = null;
let sessionId = null;
let busy = false;
let current = null;          // the assistant message being streamed
let attachments = [];        // [{kind, text | block_id, label}]
const cards = new Map();     // proposal id -> {el, proposal, state}

const log = () => $('#chat-log');

// Model output is untrusted: render markdown, then strip anything dangerous.
function markdown(text) {
  const el = h('div', { class: 'md' });
  el.innerHTML = DOMPurify.sanitize(marked.parse(text || ''), { FORBID_TAGS: ['style', 'form', 'input', 'img'] });
  el.querySelectorAll('a').forEach((a) => { a.target = '_blank'; a.rel = 'noreferrer'; });
  return el;
}

function scrollDown() { log().scrollTop = log().scrollHeight; }

function add(el) { log().append(el); scrollDown(); return el; }
const note = (text) => add(h('div', { class: 'msg note' }, text));

function assistantBubble(text = '') {
  const el = h('div', { class: 'msg assistant' }, markdown(text));
  add(el);
  return { el, text };
}

function setBusy(value) {
  busy = value;
  $('#chat-stop').hidden = !value;
  $('#chat-send').classList.toggle('queued', value);
  $('#chat-send').title = value ? 'Send (delivered when the assistant reaches a safe point)' : 'Send (Enter)';
}

// --- opening a session's chat ------------------------------------------------

export const openChat = guard(async (id) => {
  ws?.close();
  ws = null;
  sessionId = id;
  cards.clear();
  current = null;
  attachments = [];
  renderAttachments();
  log().replaceChildren();
  renderModels();
  if (!id) return;

  const host = hostOf(activeSession());
  const off = host?.ai_policy === 'off';
  $('#chat-text').disabled = off;
  $('#chat-send').disabled = off;
  if (off) { note('The assistant is turned off for this host (host settings → AI policy).'); return; }

  const data = await json('GET', `/api/sessions/${id}/messages`);
  if (id !== sessionId) return;
  for (const message of data.messages) {
    if (message.role === 'user') add(h('div', { class: 'msg user' }, message.text));
    else {
      const bubble = assistantBubble(message.text);
      for (const proposal of message.proposals) addCard(bubble, proposal, proposal.status);
    }
  }
  if (!data.messages.length) {
    note(anyKey() ? 'Describe what you want to check. The assistant sees your recent commands and their output.'
      : 'Add an API key in Settings (⌘,) to use the assistant.');
  }
  showUsage(data.usage);
  setBusy(data.busy);
  connect(id);
});

function connect(id) {
  const connection = socket(`/ws/chat/${id}`);
  ws = connection;
  connection.onmessage = (message) => handle(JSON.parse(message.data));
  connection.onclose = () => {
    if (ws === connection && sessionId === id) setTimeout(() => { if (ws === connection) connect(id); }, 1500);
  };
}

const anyKey = () => Object.values(state.providers).some((p) => p.has_key);

// --- server events -----------------------------------------------------------

function handle(event) {
  switch (event.type) {
    case 'assistant_start':
      current = assistantBubble();
      break;
    case 'text_delta':
      if (!current) current = assistantBubble();
      current.text += event.text;
      current.el.firstChild.replaceWith(markdown(current.text));
      scrollDown();
      break;
    case 'proposal':
      if (!current) current = assistantBubble();
      addCard(current, event.proposal, 'pending');
      break;
    case 'proposal_status':
      updateCard(event);
      break;
    case 'usage':
      showUsage(event);
      break;
    case 'error':
      add(h('div', { class: 'msg error' }, event.message || 'Something went wrong.'));
      break;
    case 'stopped':
      note('Stopped.');
      break;
    case 'done':
      current = null;
      setBusy(false);
      for (const card of cards.values()) {
        if (!FINAL[card.state.status]) { card.state = { status: 'rejected' }; renderCard(card); }
      }
      break;
    default:
  }
}

function showUsage(usage) {
  if (!usage || !usage.input_tokens) { $('#chat-usage').textContent = ''; return; }
  const tokens = usage.input_tokens + usage.output_tokens;
  const cost = usage.cost_usd ? ` · $${usage.cost_usd.toFixed(usage.cost_usd < 0.1 ? 3 : 2)}` : '';
  $('#chat-usage').textContent = `${tokens.toLocaleString()} tokens${cost}`;
}

// --- command cards -----------------------------------------------------------

function addCard(bubble, proposal, status) {
  const card = { el: h('div', { class: 'card' }), proposal, command: proposal.command, state: { status } };
  cards.set(proposal.id, card);
  bubble.el.append(card.el);
  renderCard(card);
  scrollDown();
}

function updateCard(event) {
  const card = cards.get(event.proposal_id);
  if (!card) return;
  card.state = event;
  if (event.command) card.command = event.command;
  renderCard(card);
  scrollDown();
}

function decide(card, decision) {
  if (ws?.readyState !== WebSocket.OPEN) { toast('Not connected to the assistant', true); return; }
  ws.send(JSON.stringify({ type: 'decide', proposal_id: card.proposal.id, decision }));
}

function renderCard(card) {
  const { proposal, state: s } = card;
  const risk = s.risk || proposal.risk;
  const button = (label, onclick, cls) => h('button', { class: cls || '', onclick }, label);
  const run = (extra = {}) => decide(card, { action: 'run', command: card.command, ...extra });
  const reject = button('Reject', () => decide(card, { action: 'reject' }));
  let actions = [];
  let extra = null;

  if (FINAL[s.status]) {
    const code = s.exit_code != null ? ` · exit ${s.exit_code}` : '';
    actions = [h('span', { class: `status ${s.status}` }, FINAL[s.status] + code)];
  } else if (s.status === 'pending' && s.needs === 'confirm') {
    extra = h('div', { class: 'reason' }, risk === 'destructive'
      ? 'This command can destroy data or stop a service. Read it once more before running.'
      : 'This changes state on a production host.');
    actions = [button('Run anyway', () => run({ confirmed: true }), 'danger'), reject];
  } else if (s.status === 'pending' && s.needs === 'force') {
    extra = h('div', { class: 'reason' }, s.reason || 'The terminal is busy.');
    actions = [button('Try again', () => run({ confirmed: true })),
      button('Run anyway', () => run({ confirmed: true, force: true }), 'danger'), reject];
  } else if (s.status === 'pending') {
    actions = [
      button('Run', () => run(), 'primary'),
      button('Insert', guard(async () => {
        await api('POST', `/api/sessions/${sessionId}/input`, { text: card.command, submit: false });
        fire('focus-terminal');
      })),
      button(card.editing ? 'Done' : 'Edit', () => { card.editing = !card.editing; renderCard(card); }),
      reject,
    ];
  } else if (s.needs === 'timeout') {
    extra = h('div', { class: 'reason' }, 'The command is still running.');
    actions = [button('Send what is there', () => decide(card, { action: 'send' })),
      button('Keep waiting', () => decide(card, { action: 'wait' })),
      button('Interrupt (Ctrl+C)', () => decide(card, { action: 'interrupt' }), 'danger')];
  } else if (s.needs === 'send') {
    extra = h('div', null,
      h('div', { class: 'reason' }, 'This host asks before sharing output. This is what would be sent:'),
      h('pre', { class: 'preview' }, s.preview || '(empty)'));
    actions = [button('Send to AI', () => decide(card, { action: 'send' }), 'primary'),
      button('Do not send', () => decide(card, { action: 'deny' }))];
  } else {
    actions = [h('span', { class: 'status' }, 'Running…')];
  }

  const command = card.editing && s.status === 'pending'
    ? h('textarea', { class: 'cmd', rows: 2, value: card.command, oninput: (e) => { card.command = e.target.value; } })
    : h('pre', { class: 'cmd' }, card.command);
  card.el.className = `card ${risk}`;
  card.el.replaceChildren(command, h('div', { class: 'body' },
    h('span', { class: `risk ${risk}` }, RISK[risk] || risk),
    proposal.summary ? h('div', null, proposal.summary) : null,
    proposal.parts?.length ? h('div', { class: 'parts' },
      proposal.parts.flatMap((part) => [h('code', null, part.token), h('span', null, part.meaning)])) : null,
    proposal.expect ? h('div', { class: 'expect' }, `Expect: ${proposal.expect}`) : null,
    extra,
    h('div', { class: 'actions' }, actions)));
}

// --- sending -----------------------------------------------------------------

function renderAttachments() {
  $('#chat-attachments').replaceChildren(...attachments.map((item, index) => h('span', {
    class: 'chip', title: 'Click to remove', onclick: () => { attachments.splice(index, 1); renderAttachments(); },
  }, `📎 ${item.label}`)));
}

export function attach(item) {
  attachments.push(item);
  renderAttachments();
  document.body.classList.remove('hide-chat');
  $('#chat-text').focus();
}

function send() {
  const input = $('#chat-text');
  const text = input.value.trim();
  if (!text || !sessionId) return;
  if (ws?.readyState !== WebSocket.OPEN) { toast('Not connected to the assistant', true); return; }
  ws.send(JSON.stringify({ type: 'user_message', text, attachments }));
  add(h('div', { class: 'msg user' }, text));
  input.value = '';
  attachments = [];
  renderAttachments();
  current = null;
  setBusy(true);
}

// --- model picker and "last request" ----------------------------------------

export function renderModels() {
  const options = (state.providers.anthropic?.models || []).map((m) => [`anthropic:${m.id}`, m.label.replace('Claude ', '')]);
  if (state.settings.gemini_model) options.push([`gemini:${state.settings.gemini_model}`, state.settings.gemini_model]);
  const provider = state.settings.provider;
  const picker = dropdown(`${provider}:${state.settings[`${provider}_model`]}`, options, guard(async (value) => {
    const [name, ...rest] = value.split(':');
    state.settings = await json('PATCH', '/api/settings', { provider: name, [`${name}_model`]: rest.join(':') });
  }));
  $('#chat-model').replaceChildren(picker);
}

async function showLastRequest() {
  if (!sessionId) return;
  const request = await json('GET', `/api/sessions/${sessionId}/last-request`);
  if (!request.messages) { toast('Nothing has been sent in this session yet'); return; }
  const parts = [h('h3', null, `${request.provider} · ${request.model}`), h('h3', null, 'System prompt'),
    h('pre', { class: 'raw' }, request.system)];
  for (const message of request.messages) {
    const body = message.text
      || message.tool_results.map((r) => JSON.stringify(r.content, null, 2)).join('\n')
      || message.tool_calls.map((c) => JSON.stringify(c.input, null, 2)).join('\n');
    const calls = message.text && message.tool_calls.length
      ? `\n\n${message.tool_calls.map((c) => JSON.stringify(c.input, null, 2)).join('\n')}` : '';
    parts.push(h('h3', null, message.role), h('pre', { class: 'raw' }, body + calls));
  }
  modal('What was sent to the model', parts, [['Close']], { wide: true });
}

export function initChat() {
  $('#chat-send').onclick = send;
  $('#chat-stop').onclick = () => ws?.send(JSON.stringify({ type: 'stop' }));
  $('#chat-request').onclick = guard(showLastRequest);
  $('#chat-attach').onclick = () => fire('attach-selection');
  $('#chat-text').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); }
  });
  on('ask-ai', (item) => attach(item));
  on('block-failed', ({ session, block }) => {
    if (session !== sessionId || busy || !anyKey()) return;
    const el = h('div', { class: 'msg note', style: 'cursor:pointer' },
      `"${block.command}" failed (exit ${block.exit_code}). Click to ask why.`);
    el.onclick = () => {
      el.remove();
      // The block is saved a moment after it ends; the context picks it up.
      $('#chat-text').value = `Why did \`${block.command}\` fail?`;
      send();
    };
    add(el);
  });
}
