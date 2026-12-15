// WebSocket link to ui-back (`/ws`, contract §5.12). Token travels as a subprotocol, never in the URL.
// Reconnects with exponential backoff and forces a reconnect when an OPEN socket goes silent (UI2-11).

import { token } from './api.js';

export class Link {
  constructor({ onMessage, onState, url = null }) {
    this.onMessage = onMessage;
    this.onState = onState;
    this.url = url || `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`;
    this.ws = null;
    this.attempts = 0;
    this.connectedAt = 0;
    this.lastMsgAt = 0;
    this.backoff = 250;
    this.timer = null;
    this.closedByUs = false;
    this.parseErrors = 0;
    this.state = 'connecting';
    this.lastError = '';
  }

  connect() {
    clearTimeout(this.timer);
    this.attempts += 1;
    this._set('connecting');
    const protos = ['aegis.v2'];
    const t = token();
    if (t) protos.push(`token.${t}`);
    let ws;
    try {
      ws = new WebSocket(this.url, protos);
    } catch (e) {
      this.lastError = 'WebSocket refused';
      this._schedule();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      this.connectedAt = performance.now();
      this.lastMsgAt = this.connectedAt;
      this.backoff = 250;
      this._set('open');
    };
    ws.onmessage = (ev) => {
      this.lastMsgAt = performance.now();
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        // Strict JSON only: a NaN token or a truncated frame is a defect upstream, shown as such.
        this.parseErrors += 1;
        this.onMessage({ type: '_invalid', data: { bytes: String(ev.data).length } });
        return;
      }
      if (msg && typeof msg === 'object') this.onMessage(msg);
    };
    ws.onerror = () => {
      this.lastError = 'socket error';
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (ev.code === 1008) this.lastError = 'refused by server (token / Origin policy)';
      else if (ev.code !== 1000 && !this.lastError) this.lastError = `closed (${ev.code})`;
      this._set('down');
      if (!this.closedByUs) this._schedule();
    };
  }

  /** Called from the render loop: an OPEN socket that sends nothing for 2 s is recycled. */
  check(now) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN && now - this.lastMsgAt > 2000) {
      this.lastError = 'silent for 2 s, reconnecting';
      try { this.ws.close(4000, 'silent'); } catch { /* ignore */ }
      this.ws = null;
      this._set('down');
      this._schedule();
    }
  }

  _schedule() {
    clearTimeout(this.timer);
    const wait = this.backoff;
    this.backoff = Math.min(this.backoff * 2, 8000);
    this.nextAt = performance.now() + wait;
    this.timer = setTimeout(() => this.connect(), wait);
  }

  _set(s) {
    this.state = s;
    if (s === 'open') this.lastError = '';
    this.onState && this.onState(s, this);
  }

  close() {
    this.closedByUs = true;
    clearTimeout(this.timer);
    if (this.ws) this.ws.close(1000, 'bye');
  }
}
