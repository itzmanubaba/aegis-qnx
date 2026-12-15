// DOM helpers. Text only ever enters the page through textContent / text nodes / setAttribute:
// this module (and the whole front end) never uses an HTML-parsing sink (see test_ui_front.py).

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/** el('li', {class: 'x', dataset: {k: 'v'}, 'aria-label': '…'}, 'text', childNode, ...) */
export function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'dataset') Object.assign(n.dataset, v);
    else if (k === 'text') n.textContent = String(v);
    else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2), v);
    else if (k === 'checked' || k === 'disabled' || k === 'selected' || k === 'value' || k === 'hidden') n[k] = v;
    else n.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of children.flat()) {
    if (c === undefined || c === null || c === false) continue;
    n.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return n;
}

/** Set text only when it changed (avoids layout churn and keeps text selectable). '—' for null. */
export function setText(node, value) {
  if (!node) return;
  const t = value === null || value === undefined || value === '' ? '—' : String(value);
  if (node.textContent !== t) node.textContent = t;
}

export function setAttr(node, name, value) {
  if (!node) return;
  const v = String(value);
  if (node.getAttribute(name) !== v) node.setAttribute(name, v);
}

export function toggleClass(node, cls, on) {
  if (node && node.classList.contains(cls) !== !!on) node.classList.toggle(cls, !!on);
}

/** Replace a set of mutually exclusive classes sharing a prefix (e.g. state-*). */
export function setPrefixedClass(node, prefix, value) {
  if (!node) return;
  const want = prefix + value;
  if (node.classList.contains(want)) return;
  for (const c of Array.from(node.classList)) if (c.startsWith(prefix)) node.classList.remove(c);
  node.classList.add(want);
}

/** Size a canvas to its CSS box at device-pixel resolution; returns {ctx,w,h} in CSS px. */
export function fitCanvas(canvas, cache) {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(1, Math.floor(canvas.clientWidth));
  const h = Math.max(1, Math.floor(canvas.clientHeight));
  if (!cache || cache.w !== w || cache.h !== h || cache.dpr !== dpr) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w, h, dpr };
}

const varCache = new Map();
/** Theme colour lookup, cached (getComputedStyle per draw call is expensive). */
export function cssVar(name) {
  let v = varCache.get(name);
  if (v === undefined) {
    v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    varCache.set(name, v);
  }
  return v;
}
export function resetCssVars() {
  varCache.clear();
}

export function download(name, text, type = 'application/x-ndjson') {
  const blob = new Blob([text], { type });
  const url = URL.createObjectURL(blob);
  const a = el('a', { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
