// Toasts (#toast, aria-live polite). Short-lived; the permanent record is the Actions log.
import { el } from '../lib/dom.js';

const MAX = 4;
export function toast(text, kind = 'info', ms = 4500) {
  const host = document.getElementById('toast');
  if (!host) return;
  const t = el('div', { class: `t ${kind}` }, String(text).slice(0, 300));
  host.append(t);
  while (host.children.length > MAX) host.firstElementChild.remove();
  setTimeout(() => t.remove(), ms);
}
