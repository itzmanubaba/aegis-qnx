// Formatting. Every number shown goes through here: non-finite or missing values render as '—',
// never 'NaN' / 'Infinity' / 'undefined'. Fixed en-US locale so screenshots do not depend on the viewer.

export const DASH = '—';

export function isNum(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

export function num(v, digits = 2) {
  return isNum(v) ? v.toFixed(digits) : DASH;
}

export function signed(v, digits = 2) {
  if (!isNum(v)) return DASH;
  const s = v.toFixed(digits);
  return v > 0 ? '+' + s : s;
}

const INT = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
export function int(v) {
  return isNum(v) ? INT.format(Math.round(v)) : DASH;
}

/** 131933248 -> "131.9M" (full value belongs in a title attribute). */
export function si(v) {
  if (!isNum(v)) return DASH;
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(1) + 'G';
  if (a >= 1e6) return (v / 1e6).toFixed(1) + 'M';
  if (a >= 1e4) return (v / 1e3).toFixed(1) + 'k';
  return INT.format(Math.round(v));
}

/** seconds -> "mm:ss.s" or "h:mm:ss" */
export function clock(s, frac = 1) {
  if (!isNum(s)) return DASH;
  const neg = s < 0;
  s = Math.abs(s);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const ss = sec.toFixed(frac).padStart(frac ? 3 + frac : 2, '0');
  const body = h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${String(m).padStart(2, '0')}:${ss}`;
  return (neg ? '-' : '') + body;
}

export function utc(d = new Date()) {
  return d.toISOString().slice(11, 19);
}

export function utcMs(wallNs) {
  if (!isNum(wallNs)) return DASH;
  return new Date(wallNs / 1e6).toISOString().slice(11, 23);
}

export function ago(ms) {
  if (!isNum(ms)) return DASH;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;
}

export function us(v) {
  if (!isNum(v)) return DASH;
  if (v >= 10000) return (v / 1000).toFixed(1) + ' ms';
  if (v >= 1000) return (v / 1000).toFixed(2) + ' ms';
  return Math.round(v) + ' µs';
}

/** Short, safe string for anything that came off the wire. */
export function str(v, max = 400) {
  if (v === null || v === undefined) return DASH;
  const s = typeof v === 'string' ? v : (typeof v === 'object' ? JSON.stringify(v) : String(v));
  return s.length > max ? s.slice(0, max - 1) + '…' : s;
}

// Human wording for the protocol enums (§4.7). The raw code is always shown next to it.
export const STATE_TEXT = {
  INIT: 'Initialising', NOMINAL: 'Nominal', CBF_CLAMPED: 'Shield clamping', WATCHDOG: 'Watchdog hold',
  FAILOVER: 'Shadow driving', ESTOP: 'E-STOP', SENSOR_FAULT: 'Sensor fault', POLICY_FAULT: 'Policy fault',
  HUMAN_SLOW: 'Human near: slowed', PROTECTIVE_STOP: 'Protective stop', FORCE_LIMIT: 'Force limit hold',
  RECOVERY: 'Recovery ramp', INFEASIBLE: 'Barrier infeasible', UNKNOWN: 'Unknown state', NOLINK: 'No telemetry',
};
export const STATE_GLYPH = {
  INIT: '…', NOMINAL: '✓', CBF_CLAMPED: '◆', WATCHDOG: '⏱', FAILOVER: '⇄', ESTOP: '■', SENSOR_FAULT: '⚠',
  POLICY_FAULT: '⚠', HUMAN_SLOW: '◔', PROTECTIVE_STOP: '◼', FORCE_LIMIT: '▲', RECOVERY: '↗', INFEASIBLE: '✕',
  UNKNOWN: '?', NOLINK: '⨯',
};
export const STATE_SEV = {
  INIT: 'info', NOMINAL: 'info', CBF_CLAMPED: 'warn', HUMAN_SLOW: 'warn', RECOVERY: 'info', FAILOVER: 'warn',
  WATCHDOG: 'warn', PROTECTIVE_STOP: 'warn', ESTOP: 'critical', SENSOR_FAULT: 'critical', POLICY_FAULT: 'critical',
  FORCE_LIMIT: 'critical', INFEASIBLE: 'critical', UNKNOWN: 'critical', NOLINK: 'critical',
};
export const KNOWN_STATES = Object.keys(STATE_TEXT).filter((s) => s !== 'NOLINK' && s !== 'UNKNOWN');

export const CLAMP_REASONS = new Set(['CLAMP_JOINT_POS', 'CLAMP_JOINT_VEL', 'TORQUE_SAT', 'HEAD_NOGO',
  'PATIENT_BODY', 'FORCE_SOFT', 'FORCE_HARD']);
export const STOP_REASONS = new Set(['SSM_STOP', 'HUMAN_SENSOR_LOST', 'POLICY_STALE', 'POLICY_NONFINITE',
  'STATE_NONFINITE', 'STATE_IMPLAUSIBLE', 'ESTOP_LATCHED', 'INFEASIBLE']);

export function normSev(s) {
  const v = String(s || '').toLowerCase();
  if (v.startsWith('crit') || v === 'error' || v === 'fatal' || v === 'emerg' || v === 'alert') return 'critical';
  if (v.startsWith('warn') || v === 'major' || v === 'minor') return 'warn';
  return 'info';
}
