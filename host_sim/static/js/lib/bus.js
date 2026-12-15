// Minimal pub/sub between panels.
const subs = new Map();
export function on(topic, fn) {
  if (!subs.has(topic)) subs.set(topic, new Set());
  subs.get(topic).add(fn);
  return () => subs.get(topic).delete(fn);
}
export function emit(topic, payload) {
  const s = subs.get(topic);
  if (!s) return;
  for (const fn of s) {
    try { fn(payload); } catch (e) { console.error(`[bus] ${topic}`, e); }
  }
}
