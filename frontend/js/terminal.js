// One terminal view per session: an xterm.js instance plus its WebSocket.
// xterm.js draws the screen; this file only moves bytes and marks blocks.

import { api, json, socket } from './api.js';
import { $, fire, guard, h, menu, state, toast } from './ui.js';

const THEMES = {
  dark: {
    background: '#262624', foreground: '#e8e6dc', cursor: '#d97757', cursorAccent: '#262624',
    selectionBackground: 'rgba(217, 119, 87, 0.35)',
    black: '#30302e', red: '#e5675a', green: '#7ab88f', yellow: '#d9a441', blue: '#7aa7d9',
    magenta: '#c49bd6', cyan: '#6fb8b8', white: '#c2c0b6',
    brightBlack: '#73726c', brightRed: '#f08a7d', brightGreen: '#9ad1ab', brightYellow: '#e8bd6a',
    brightBlue: '#9cc0e8', brightMagenta: '#d7b6e4', brightCyan: '#8fd0d0', brightWhite: '#faf9f5',
  },
  light: {
    background: '#faf9f5', foreground: '#141413', cursor: '#c6613f', cursorAccent: '#faf9f5',
    selectionBackground: 'rgba(198, 97, 63, 0.25)',
    black: '#141413', red: '#c0392b', green: '#3f8f5f', yellow: '#a8760f', blue: '#2f6aa8',
    magenta: '#8a4fa3', cyan: '#2f8585', white: '#73726c',
    brightBlack: '#73726c', brightRed: '#d9534a', brightGreen: '#4fa873', brightYellow: '#c08a1a',
    brightBlue: '#4a86c5', brightMagenta: '#a56bbd', brightCyan: '#3f9e9e', brightWhite: '#3d3d3a',
  },
};
const encoder = new TextEncoder();

export function currentTheme() {
  const wanted = state.settings.theme;
  if (wanted === 'dark' || wanted === 'light') return wanted;
  return matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
}

export class TermView {
  constructor(session) {
    this.session = session;
    this.live = session.status === 'live';
    this.offset = 0;       // how many log bytes we already have (for reconnects)
    this.unacked = 0;
    this.blocks = [];
    this.cwd = session.last_cwd || '';
    this.closed = false;

    this.notice = h('div', { class: 'notice', hidden: true });
    this.el = h('div', { class: 'term-view', hidden: true }, this.notice);
    $('#terminals').append(this.el);

    this.term = new Terminal({
      fontSize: state.settings.font_size,
      fontFamily: state.settings.font_family,
      scrollback: state.settings.scrollback,
      theme: THEMES[currentTheme()],
      cursorBlink: this.live,
      disableStdin: !this.live,
      allowProposedApi: true,
      macOptionIsMeta: true,
    });
    this.fit = new FitAddon.FitAddon();
    this.search = new SearchAddon.SearchAddon();
    this.term.loadAddon(this.fit);
    this.term.loadAddon(this.search);
    this.term.loadAddon(new WebLinksAddon.WebLinksAddon());
    this.term.open(this.el);

    // Cmd+… shortcuts belong to the app (handled in main.js), not to the shell.
    this.term.attachCustomKeyEventHandler((event) => !event.metaKey);
    this.term.onData((data) => this.send(encoder.encode(data)));
    this.term.onBinary((data) => this.send(Uint8Array.from(data, (c) => c.charCodeAt(0))));
    this.term.onResize(({ cols, rows }) => this.control({ type: 'resize', cols, rows }));

    let timer;
    this.observer = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => this.refit(), 40);
    });
    this.observer.observe(this.el);

    if (this.live) this.connect(); else this.replay();
  }

  // --- connection ---------------------------------------------------------

  connect() {
    const ws = socket(`/ws/terminal/${this.session.id}`, `&from=${this.offset}`);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;
    ws.onopen = () => this.control({ type: 'resize', cols: this.term.cols, rows: this.term.rows });
    ws.onmessage = (message) => {
      if (typeof message.data === 'string') {
        const event = JSON.parse(message.data);
        // "attached" comes first and must be applied before any replayed bytes.
        if (event.type === 'attached') { this.handle(event); return; }
        // An empty write runs its callback after everything before it was
        // drawn, so the event lands at the right place on screen.
        this.term.write('', () => this.handle(event));
        return;
      }
      const bytes = new Uint8Array(message.data);
      this.offset += bytes.length;
      this.term.write(bytes, () => this.ack(bytes.length));
    };
    ws.onclose = (event) => {
      if (this.closed || !this.live) return;
      if (event.code === 4000) { this.setNotice('Opened in another window'); return; }
      this.setNotice('Reconnecting…');
      setTimeout(() => { if (!this.closed && this.live) this.connect(); }, 1000);
    };
  }

  send(bytes) { if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(bytes); }
  control(message) { if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(message)); }

  // Flow control: tell the server how much we have actually drawn, so it can
  // stop reading the shell when we fall behind (`cat` of a huge file).
  ack(count) {
    this.unacked += count;
    if (this.unacked >= 32768) this.flushAck();
    else if (!this.ackTimer) this.ackTimer = setTimeout(() => this.flushAck(), 200);
  }
  flushAck() {
    clearTimeout(this.ackTimer);
    this.ackTimer = null;
    if (this.unacked) this.control({ type: 'ack', bytes: this.unacked });
    this.unacked = 0;
  }

  handle(event) {
    if (event.type === 'attached') {
      this.setNotice('');
      if (event.offset !== this.offset) {
        // The server replays from another place than we expected: start clean.
        this.term.reset();
        this.blocks = [];
        this.offset = event.offset;
      }
      if (event.cwd) this.setCwd(event.cwd);
    } else if (event.type === 'block_start') {
      this.startBlock(event.block);
    } else if (event.type === 'block_end') {
      this.endBlock(event.block);
    } else if (event.type === 'cwd') {
      this.setCwd(event.path);
    } else if (event.type === 'exit') {
      this.live = false;
      this.term.options.disableStdin = true;
      this.term.options.cursorBlink = false;
      this.term.write('\r\n\x1b[2m— session ended —\x1b[0m\r\n');
      fire('session-ended', this.session.id);
    }
  }

  async replay() {
    try {
      const response = await api('GET', `/api/sessions/${this.session.id}/log`);
      const bytes = new Uint8Array(await response.arrayBuffer());
      if (Number(response.headers.get('X-Log-Start')) > 0) this.setNotice('Showing the end of a long log');
      this.term.write(bytes, () => this.term.write('\r\n\x1b[2m— session ended —\x1b[0m\r\n'));
    } catch (error) { toast(error.message, true); }
  }

  // --- blocks -------------------------------------------------------------

  startBlock(block) {
    // The marker goes on the line above the cursor: that is where the command is.
    const marker = this.term.registerMarker(-1);
    if (!marker) return;
    const decoration = this.term.registerDecoration({ marker, x: 0, width: 1 });
    const entry = { ...block, marker, decoration, el: null };
    decoration?.onRender((el) => {
      entry.el = el;
      this.paintBlock(entry);
      el.onclick = (event) => this.blockMenu(event, entry);
    });
    this.blocks.push(entry);
  }

  endBlock(block) {
    const entry = this.blocks.find((b) => b.id === block.id);
    if (!entry) return;
    Object.assign(entry, block, { done: true });
    this.paintBlock(entry);
    if (block.exit_code) fire('block-failed', { session: this.session.id, block });
  }

  paintBlock(entry) {
    if (!entry.el) return;
    // Add classes; xterm's own class on this element positions it, so keep it.
    entry.el.classList.add('block-bar');
    entry.el.classList.toggle('ok', !!entry.done && !entry.exit_code);
    entry.el.classList.toggle('fail', !!entry.done && !!entry.exit_code);
    entry.el.classList.toggle('ai', entry.origin === 'ai');
    entry.el.title = entry.command + (entry.done && entry.exit_code != null ? `  (exit ${entry.exit_code})` : '');
  }

  blockMenu(event, entry) {
    const copy = (text) => navigator.clipboard.writeText(text).then(() => toast('Copied'));
    const output = async () => (await json('GET', `/api/blocks/${entry.id}`)).output_text || '';
    menu(event, [
      ['Copy command', () => copy(entry.command)],
      ['Copy output', guard(async () => copy(await output()))],
      ['Ask AI about this', () => fire('ask-ai', { kind: 'block', block_id: entry.id, label: entry.command })],
      null,
      ['Put command on the prompt', () => this.type(entry.command)],
      ['Save as snippet', () => fire('save-snippet', entry.command)],
    ]);
  }

  jumpBlock(direction) {
    const top = this.term.buffer.active.viewportY;
    const lines = this.blocks.map((b) => b.marker.line).filter((line) => line >= 0);
    const target = direction < 0
      ? lines.filter((line) => line < top).pop()
      : lines.find((line) => line > top);
    if (target != null) this.term.scrollToLine(target);
  }

  // --- helpers ------------------------------------------------------------

  type(text) {
    return guard(() => api('POST', `/api/sessions/${this.session.id}/input`, { text, submit: false }))()
      .then(() => this.term.focus());
  }

  setCwd(path) { this.cwd = path || ''; if (state.activeId === this.session.id) fire('header'); }
  setNotice(text) { this.notice.textContent = text; this.notice.hidden = !text; }
  selection() { return this.term.getSelection(); }

  refit() {
    if (this.el.hidden || !this.el.clientWidth) return;
    try { this.fit.fit(); } catch { /* not laid out yet */ }
  }

  show() { this.el.hidden = false; this.refit(); this.term.focus(); }
  hide() { this.el.hidden = true; }

  applySettings() {
    this.term.options.fontSize = state.settings.font_size;
    this.term.options.fontFamily = state.settings.font_family;
    this.term.options.theme = THEMES[currentTheme()];
    this.refit();
  }

  dispose() {
    this.closed = true;
    this.observer.disconnect();
    this.ws?.close();
    this.term.dispose();
    this.el.remove();
  }
}
