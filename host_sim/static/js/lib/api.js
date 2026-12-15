// REST client for the ui-back API (contract §5.12). Never throws: every call resolves to
// {ok, status, data, error, ms}. Every request has a deadline (AbortController).

const PLACEHOLDER = '__AEGIS_TOKEN__';

export function readToken() {
  const m = document.querySelector('meta[name="aegis-token"]');
  const t = m ? (m.getAttribute('content') || '').trim() : '';
  return /^[0-9a-fA-F]{16,128}$/.test(t) && t !== PLACEHOLDER ? t : '';
}

const TOKEN = readToken();
export const hasToken = () => TOKEN !== '';
export const token = () => TOKEN;

async function request(method, path, body, timeoutMs) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  const t0 = performance.now();
  const headers = { Accept: 'application/json' };
  if (TOKEN) headers['X-Aegis-Token'] = TOKEN;
  const init = { method, headers, signal: ctl.signal, cache: 'no-store', credentials: 'same-origin' };
  if (method !== 'GET') {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body ?? {});
  }
  try {
    const res = await fetch(path, init);
    const ms = performance.now() - t0;
    let data = null;
    const ctype = res.headers.get('content-type') || '';
    if (ctype.includes('json')) {
      try { data = await res.json(); } catch { data = null; }
    } else {
      try { data = await res.text(); } catch { data = null; }
    }
    if (!res.ok) {
      return { ok: false, status: res.status, data, error: describeError(res.status, data), ms };
    }
    if (data && typeof data === 'object' && data.ok === false) {
      return { ok: false, status: res.status, data, error: String(data.error || 'request refused'), ms };
    }
    return { ok: true, status: res.status, data, error: null, ms };
  } catch (e) {
    const ms = performance.now() - t0;
    const aborted = e && e.name === 'AbortError';
    return { ok: false, status: 0, data: null, error: aborted ? `no answer within ${timeoutMs} ms` : 'network error', ms, timeout: aborted };
  } finally {
    clearTimeout(timer);
  }
}

function describeError(status, data) {
  let detail = '';
  if (data && typeof data === 'object') {
    const d = data.detail ?? data.error;
    if (Array.isArray(d)) detail = d.map((x) => (x && (x.msg || x.message)) || String(x)).join('; ');
    else if (d) detail = typeof d === 'string' ? d : JSON.stringify(d);
  } else if (typeof data === 'string') {
    detail = data.slice(0, 160);
  }
  const what = { 403: 'forbidden (token/Host/Origin)', 404: 'not found', 409: 'conflict', 422: 'rejected parameters',
    429: 'rate limited', 502: 'target error', 503: 'unavailable' }[status] || `HTTP ${status}`;
  return detail ? `${what}: ${detail.slice(0, 240)}` : what;
}

export const apiGet = (path, timeoutMs = 4000) => request('GET', path, null, timeoutMs);

/**
 * POST with a deadline. Retries are only for idempotent requests (E-STOP latch); everything
 * else is sent exactly once and reports "outcome unknown" on timeout.
 */
export async function apiPost(path, body, { timeoutMs = 8000, retries = 0 } = {}) {
  let last;
  for (let i = 0; i <= retries; i++) {
    last = await request('POST', path, body, timeoutMs);
    if (last.ok || (last.status >= 400 && last.status < 500)) break;
  }
  return last;
}
