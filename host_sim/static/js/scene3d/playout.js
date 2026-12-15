// Frame playout buffer (contract §5.13: 50 ms playout delay; frames exactly as §5.6).
//
// Live mode: a local clock is mapped onto sim_t (offset tracks the earliest arrival, creeps slowly for drift);
// the scene is drawn at sim time (now - offset - delay). Poses are interpolated (lerp positions, slerp
// quaternions) between the two bracketing frames and HELD at the newest frame: never extrapolated.
// Replay mode: frames pushed by ui-front are played at `speed` from the first buffered frame; seek() scrubs.
// A backwards jump of sim_t (> 0.25 s) or a new run_id flushes the buffer.

export const PLAYOUT_DELAY_S = 0.050;
const MAX_FRAMES = 1800;

function slerp(out, a, b, t) {            // quaternions as [w,x,y,z]
  let [aw, ax, ay, az] = a; let [bw, bx, by, bz] = b;
  let cos = aw * bw + ax * bx + ay * by + az * bz;
  if (cos < 0) { cos = -cos; bw = -bw; bx = -bx; by = -by; bz = -bz; }
  let k0, k1;
  if (cos > 0.9995) { k0 = 1 - t; k1 = t; } else {
    const th = Math.acos(cos), s = Math.sin(th);
    k0 = Math.sin((1 - t) * th) / s; k1 = Math.sin(t * th) / s;
  }
  out[0] = aw * k0 + bw * k1; out[1] = ax * k0 + bx * k1; out[2] = ay * k0 + by * k1; out[3] = az * k0 + bz * k1;
  const n = Math.hypot(out[0], out[1], out[2], out[3]) || 1;
  out[0] /= n; out[1] /= n; out[2] /= n; out[3] /= n;
  return out;
}

function lerpPose(a, b, t) {               // [x,y,z,qw,qx,qy,qz]
  if (!a) return b; if (!b) return a;
  const q = slerp([0, 0, 0, 0], a.slice(3, 7), b.slice(3, 7), t);
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t, q[0], q[1], q[2], q[3]];
}

function lerpArr(a, b, t) {
  if (!Array.isArray(a) || !Array.isArray(b)) return a ?? b;
  return a.map((v, i) => (v == null || b[i] == null) ? (v ?? b[i]) : v + (b[i] - v) * t);
}

export class Playout {
  constructor() { this.reset(); this.replay = null; this.paused = false; this.forcedT = null; }

  reset() {
    this.poses = []; this.telem = []; this.events = []; this.offset = null; this.runId = null;
    this.firedEventIds = new Set(); this.lastT = -Infinity; this.resets = (this.resets || 0) + 1;
  }

  _clock() { return performance.now() / 1000; }

  _admit(t, runId) {
    if (runId && this.runId && runId !== this.runId) this.reset();
    if (runId) this.runId = runId;
    const newest = this.poses.length ? this.poses[this.poses.length - 1].t : null;
    if (newest != null && t < newest - 0.25 && !this.replay) this.reset();
    if (!this.replay) {
      const o = this._clock() - t;
      if (this.offset == null || o < this.offset) this.offset = o; else this.offset += (o - this.offset) * 0.002;
    }
  }

  pushPose(f) {
    if (!f || typeof f.sim_t !== 'number' || !f.twins) return;
    this._admit(f.sim_t, f.run_id);
    const arr = this.poses;
    if (arr.length && f.sim_t <= arr[arr.length - 1].t) {
      if (f.sim_t === arr[arr.length - 1].t) arr[arr.length - 1] = { t: f.sim_t, f };
      else { arr.push({ t: f.sim_t, f }); arr.sort((a, b) => a.t - b.t); }
    } else arr.push({ t: f.sim_t, f });
    if (arr.length > MAX_FRAMES && !this.replay) arr.splice(0, arr.length - MAX_FRAMES);
  }

  pushTelem(f) {
    if (!f || typeof f.sim_t !== 'number') return;
    if (!this.poses.length) this._admit(f.sim_t, null);
    this.telem.push({ t: f.sim_t, f });
    if (this.telem.length > MAX_FRAMES && !this.replay) this.telem.splice(0, this.telem.length - MAX_FRAMES);
  }

  pushEvent(e) {
    if (!e) return;
    this.events.push({ t: typeof e.sim_t === 'number' ? e.sim_t : null, e });
    if (this.events.length > 400) this.events.splice(0, this.events.length - 400);
  }

  setReplay(r) {
    this.replay = r ? { runId: r.run_id, speed: Number(r.speed) || 1, start: this._clock(), t0: null } : null;
    this.reset();
  }

  seek(t) { if (this.replay) { this.replay.t0 = t; this.replay.start = this._clock(); } }

  // Current playout sim time.
  now() {
    if (this.forcedT != null) return this.forcedT;
    if (!this.poses.length) return null;
    if (this.replay) {
      if (this.replay.t0 == null) { this.replay.t0 = this.poses[0].t; this.replay.start = this._clock(); }
      const t = this.replay.t0 + (this._clock() - this.replay.start) * this.replay.speed;
      return Math.min(t, this.poses[this.poses.length - 1].t);
    }
    return this._clock() - this.offset - PLAYOUT_DELAY_S;
  }

  // Interpolated pose frame at sim time t (held at the ends; never extrapolated).
  sample(t) {
    const P = this.poses; if (!P.length) return null;
    if (t == null || t >= P[P.length - 1].t) return { t: P[P.length - 1].t, f: P[P.length - 1].f, a: 1, held: true };
    if (t <= P[0].t) return { t: P[0].t, f: P[0].f, a: 0, held: true };
    let lo = 0, hi = P.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (P[m].t <= t) lo = m; else hi = m; }
    const A = P[lo], B = P[hi], a = (t - A.t) / Math.max(1e-9, B.t - A.t);
    const twins = {};
    for (const tw of Object.keys(B.f.twins)) {
      const ta = A.f.twins[tw], tb = B.f.twins[tw];
      if (!ta) { twins[tw] = tb; continue; }
      const bodies = {};
      for (const k of Object.keys(tb.bodies || {})) bodies[k] = lerpPose(ta.bodies?.[k], tb.bodies[k], a);
      twins[tw] = { ...tb, q: lerpArr(ta.q, tb.q, a), bodies,
                    probe_force_n: (ta.probe_force_n ?? 0) + ((tb.probe_force_n ?? 0) - (ta.probe_force_n ?? 0)) * a };
    }
    const humans = {};
    for (const k of Object.keys(B.f.humans || {})) humans[k] = lerpPose(A.f.humans?.[k], B.f.humans[k], a);
    return { t, a, f: { ...B.f, sim_t: t, twins, humans }, held: false };
  }

  telemAt(t) {
    const T = this.telem; if (!T.length) return null;
    if (t == null) return T[T.length - 1].f;
    let best = null;
    for (let i = T.length - 1; i >= 0; i--) if (T[i].t <= t) { best = T[i].f; break; }
    return best ?? T[0].f;
  }

  // Events whose sim_t has been reached by the playout clock (each fired once).
  due(t) {
    const out = [];
    for (const { t: et, e } of this.events) {
      const id = e.id ?? `${e.kind}@${et}`;
      if (this.firedEventIds.has(id)) continue;
      if (et == null || t == null || et <= t) { this.firedEventIds.add(id); out.push(e); }
    }
    if (this.firedEventIds.size > 2000) this.firedEventIds = new Set([...this.firedEventIds].slice(-1000));
    return out;
  }

  // Drop frames that are well behind the playout head (bounded memory in live mode).
  trim(t) {
    if (this.replay || t == null) return;
    const keepFrom = t - 3.0;
    while (this.poses.length > 2 && this.poses[1].t < keepFrom) this.poses.shift();
    while (this.telem.length > 2 && this.telem[1].t < keepFrom) this.telem.shift();
  }
}
