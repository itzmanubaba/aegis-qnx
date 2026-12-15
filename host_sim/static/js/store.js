// Client state. Single source for every panel; frames are kept exactly as received (contract §5.6)
// plus a compact telemetry history for charts and the timeline.

import { isNum } from './lib/fmt.js';

export const HIST_SECONDS = 180;           // ring covers the longest chart window + timeline

export const store = {
  config: null,            // /api/config
  manifest: null,          // /api/world/manifest
  hello: null,             // first WS message
  bootId: null,
  runId: null,
  labels: {},
  n: 0,                    // joints
  robot: null,             // manifest.robot
  telem: null,             // last aegis.telem.v2
  telemAt: 0,              // performance.now() of last telem
  pose: null,              // last aegis.pose.v1
  poseAt: 0,
  status: null,            // last aegis.status.v2
  statusAt: 0,
  brain: null,             // last brain stats
  brainAt: 0,
  hist: [],                // compact history (see pushTelem)
  epoch: 0,                // bumps on boot_id change / sim time rewind: panels drop cached data
  paused: false,
  pausedAt: null,          // sim_t at pause
  replay: null,            // {run_id, speed} while replaying
  recording: false,
  feature: {},
  lastSimT: null,
};

function arr(a) {
  return Array.isArray(a) ? a : [];
}

/** Keep only what the charts and timeline need; all numbers stay null when not finite. */
export function pushTelem(f, nowPerf) {
  const t = f.sim_t;
  if (!isNum(t)) return false;
  let rewound = false;
  if (store.lastSimT !== null && t < store.lastSimT - 0.5) {
    store.hist.length = 0;
    rewound = true;
  }
  store.lastSimT = t;
  const q = f.qnx || {};
  const P = f.P || {};
  const U = f.U || {};
  store.hist.push({
    t,
    at: nowPerf,
    state: typeof q.state === 'string' ? q.state : null,
    role: typeof q.role === 'string' ? q.role : null,
    epoch: isNum(q.epoch) ? q.epoch : null,
    reasons: arr(q.reasons),
    faults: arr(f.faults_active),
    clamp: arr(q.clamp),
    tau_ai: arr(P.tau_ai),
    tau_safe: arr(P.tau_safe),
    dq: arr(P.dq),
    u_tau: arr(U.tau),
    u_dq: arr(U.dq),
    pf: isNum(P.probe_force_n) ? P.probe_force_n : null,
    uf: isNum(U.probe_force_n) ? U.probe_force_n : null,
    link: !!f.link,
  });
  const cut = t - HIST_SECONDS;
  if (store.hist.length > 64 && store.hist[0].t < cut) {
    let i = 0;
    while (i < store.hist.length && store.hist[i].t < cut) i++;
    store.hist.splice(0, i);
  }
  return rewound;
}

export function resetSession() {
  store.hist.length = 0;
  store.telem = null;
  store.pose = null;
  store.status = null;
  store.brain = null;
  store.lastSimT = null;
  store.epoch += 1;
}

export function nJoints() {
  if (store.n) return store.n;
  const t = store.telem;
  if (t && t.P && Array.isArray(t.P.q)) return t.P.q.length;
  return 0;
}

export function jointNames() {
  const r = store.robot;
  const n = nJoints();
  const names = r && Array.isArray(r.joint_names) ? r.joint_names : [];
  return Array.from({ length: n }, (_, j) => names[j] || `j${j}`);
}

export function limitsFor(j) {
  const r = store.robot || {};
  const g = (k) => (Array.isArray(r[k]) && isNum(r[k][j]) ? r[k][j] : null);
  return {
    qMin: g('q_min'), qMax: g('q_max'), qHardMin: g('q_hard_min'), qHardMax: g('q_hard_max'),
    dqMax: g('dq_max'), tauMax: g('tau_max'),
    delta: isNum(r.delta) ? r.delta : 0.05,
  };
}
