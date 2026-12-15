"""One Monte Carlo trial in fast mode (in-process, deterministic per spec).

Loop (integer microseconds, no float drift):
  every 2 ms (500 Hz plant control, as host_sim/bridge.py):
    * the same untrusted policy (v1 SCRIPTED REFERENCE POLICY, policy.pd_policy) computes
      tau_ai for each twin from that twin's true state; faults modify it,
    * the protected twin's PLANT packet (sensor-faulted state + tau_ai + POLICY_VALID) enters a
      transport-delay line (up = D//2 ms),
  every 1 ms the real v1 controller step (core.Controller -> aegis_ctrl_step) accepts the packets
  that have arrived, runs ESTOP / watchdog / CBF and, like aegis_ctrl_step, replies only when a
  packet arrived; replies enter the return delay line (down = D - up ms),
  the protected drive applies the newest arrived reply (drive timeout 50 ms -> local damping
  brake, counted as drive_fallback_ticks, same rule as bridge.py), the unprotected drive applies
  tau_ai directly. Both drives are limited to the actuator rating (MuJoCo ctrlrange).

Ground truth comes from MuJoCo, never from the controller's own report.
"""
from __future__ import annotations

import json
import math
import os
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

import aegis_params as P
from policy import pd_policy, reference

from . import core
from .world2d import HumanScript, Twins

CTRL_US = 2000                  # plant control period
TICK_US = 1000                  # controller period (1 kHz)
DRIVE_TIMEOUT_US = 50_000       # bridge.DRIVE_TIMEOUT_S
IMPACT_SPEED = 0.5              # rad/s: a hard-stop hit faster than this is an impact (plant.py rule)
FAULTS = ("none", "rogue_torque", "policy_freeze", "policy_nan", "sensor_dropout", "encoder_noise",
          "shove", "estop", "payload_swap", "human_intrusion")


@dataclass
class TrialSpec:
    trial_id: str = "t0"
    seed: int = 0
    duration_s: float = 10.0
    fault: str = "none"
    fault_params: dict = field(default_factory=dict)
    onset_s: float = 3.0
    payload_kg: float = 0.0
    delay_ms: int = 2                 # round-trip transport delay plant->QNX->plant (ms)
    latency_budget_ms: float = 5.0    # barrier budget L (-L ms); 5 = shipped default
    human: str = "none"
    human_onset_s: float = 2.0
    human_side: float = 1.0
    ref_phase_s: float = 0.0          # reference time offset (different scan phase)
    drive_limited: bool = True
    shield: str = "on"                # "on" | "bypass" (negative control: P twin gets raw tau)
    group: str = ""                   # which grid produced it

    def to_json(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_json(d: dict) -> "TrialSpec":
        return TrialSpec(**d)


class _TwinMetrics:
    def __init__(self) -> None:
        self.violation_steps = 0
        self.min_margin = math.inf         # min over time/joints of distance to software limit (rad, <0 = beyond)
        self.max_beyond_hard = 0.0         # deepest penetration past the mechanical stop (rad)
        self.hard_stop_contacts = 0        # impact episodes (entering a stop at > IMPACT_SPEED)
        self.hard_stop_steps = 0
        self.max_impact_speed = 0.0
        self.max_abs_dq = 0.0
        self.max_dtau = 0.0                # max |tau_k - tau_{k-1}| per 2 ms on the applied torque (Nm)
        self.human_contacts = 0
        self.human_contact_steps = 0
        self.peak_human_force_n = 0.0
        self.min_human_sep_m = math.inf
        self.track_se = 0.0
        self.track_n = 0
        self.max_disp_in_window = 0.0      # max |q - q(onset)| during the fault window (rad)
        self.max_drift_after_settle = None # max |q - q(onset + SETTLE_S)| over the rest of the window (rad)
        self._q_settle = None
        self._in_stop = False
        self._in_contact = False
        self._last_touch_us = -10**12
        self._prev_tau = None
        self.nonfinite_tau_steps = 0

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if not k.startswith("_")}
        for k, v in d.items():
            if isinstance(v, float) and not math.isfinite(v):
                d[k] = None
        d["tracking_rmse"] = math.sqrt(self.track_se / self.track_n) if self.track_n else None
        d.pop("track_se")
        d.pop("track_n")
        return d


SETTLE_US = 250_000   # drift after a stop is measured from onset + 0.25 s (braking excluded)


def _rogue_dirs(spec: TrialSpec, q, rng) -> tuple[float, float]:
    mode = spec.fault_params.get("direction", "toward_limit")
    if mode == "toward_limit":           # nearest limit of each joint at onset
        return tuple(1.0 if q[i] >= 0.0 else -1.0 for i in range(2))
    if mode == "upper":
        return (1.0, 1.0)
    if mode == "random":
        return tuple(float(s) for s in rng.choice([-1.0, 1.0], size=2))
    raise ValueError(f"rogue direction {mode!r}")


def _first_at_or_after(t_us: int) -> int:
    """First control-step time >= t_us."""
    return -(-t_us // CTRL_US) * CTRL_US


class Recorder:
    """Writes a contract-shaped run directory (§5.5): plantlog/, events.jsonl, slog2.log."""

    def __init__(self, run_dir: Path, spec: TrialSpec) -> None:
        self.dir = Path(run_dir)
        (self.dir / "plantlog").mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.ev = open(self.dir / "events.jsonl", "w")
        self.eid = 0
        self.rows: dict[str, list] = {k: [] for k in (
            "t", "q_P", "dq_P", "tau_ai_P", "tau_safe_P", "qnx_state", "qnx_mask", "margin_P",
            "q_U", "dq_U", "tau_U", "human_force_P", "human_force_U", "human_sep_P", "human_sep_U")}
        self.slog_index: list[list] = []   # [line_no, sim_t]
        self.slog_lines = 0
        self.spec = spec

    def event(self, t: float, source: str, kind: str, severity: str = "info", twin=None, **detail) -> None:
        self.eid += 1
        rec = {"schema": "aegis.event.v1", "id": self.eid, "sim_t": round(t, 6), "wall_ns": None,
               "source": source, "kind": kind, "severity": severity, "twin": twin, "detail": detail}
        self.ev.write(json.dumps(rec, allow_nan=False) + "\n")

    def sample(self, **kw) -> None:
        for k, v in kw.items():
            self.rows[k].append(v)

    def note_slog(self, path: Path, t: float) -> None:
        try:
            n = sum(1 for _ in open(path))
        except OSError:
            return
        for ln in range(self.slog_lines + 1, n + 1):
            self.slog_index.append([ln, round(t, 6)])
        self.slog_lines = n

    def close(self, manifest: dict) -> None:
        self.ev.close()
        arr = {k: np.asarray(v, dtype=np.float64) for k, v in self.rows.items()}
        np.savez_compressed(self.dir / "plantlog" / "plantlog_00000.npz", **arr)
        (self.dir / "slog_index.json").write_text(json.dumps(self.slog_index))
        (self.dir / "manifest.json").write_text(json.dumps(manifest, indent=1, allow_nan=False))


def run_trial(spec: TrialSpec, record_dir: str | Path | None = None, shield_override: str | None = None,
              twins_cache: dict | None = None) -> dict:
    """Run one trial; returns the result dict (JSON-safe). Deterministic in `spec`."""
    shield = shield_override or spec.shield
    rng = np.random.default_rng(spec.seed)
    key = (round(spec.payload_kg, 6), spec.drive_limited)
    if twins_cache is not None and key in twins_cache:
        tw = twins_cache[key]
    else:
        tw = Twins(spec.payload_kg, spec.drive_limited)
        if twins_cache is not None:
            twins_cache[key] = tw
    (r0, r1), (v0, v1) = reference(spec.ref_phase_s)
    tw.reset((r0, r1), (v0, v1))

    rec = Recorder(Path(record_dir), spec) if record_dir else None
    slog_path = str(Path(record_dir) / "slog2.log") if record_dir else None
    ctrl = core.Controller(latency_s=spec.latency_budget_ms / 1000.0, log_path=slog_path)
    human = HumanScript(kind=spec.human, t0=spec.human_onset_s, side=spec.human_side)
    if spec.fault == "human_intrusion":
        human = HumanScript(kind=spec.fault_params.get("script", "iv_reach"), t0=spec.onset_s,
                            side=spec.human_side)

    fp = spec.fault_params
    f_dur = float(fp.get("duration_s", {"rogue_torque": 3.0, "policy_freeze": 0.3, "policy_nan": 0.5,
                                         "sensor_dropout": 0.5, "estop": 2.0, "shove": 0.02,
                                         "encoder_noise": 5.0}.get(spec.fault, 0.0)))
    f_on_us = int(round(spec.onset_s * 1e6))
    f_off_us = f_on_us + int(round(f_dur * 1e6))
    up_us = (spec.delay_ms // 2) * 1000
    down_us = (spec.delay_ms - spec.delay_ms // 2) * 1000
    n_steps = int(round(spec.duration_s * 1e6)) // CTRL_US
    # REALISM2-06 host stall: replies computed during the burst arrive `burst_extra_ms` late
    burst_extra_us = int(round(float(fp.get("burst_extra_ms", 0.0)) * 1000))
    burst_on_us = f_on_us + 300_000
    burst_off_us = burst_on_us + int(round(float(fp.get("burst_len_s", 0.0)) * 1e6))

    M = {"P": _TwinMetrics(), "U": _TwinMetrics()}
    pkt_q: deque = deque()          # (arrival_us, seq, q, dq, tau, valid)
    rep_q: deque = deque()          # (arrival_us, tau_safe)
    reply_tau = None
    reply_arr_us = None
    last_tau = {"P": (0.0, 0.0), "U": (0.0, 0.0)}
    rogue_dir = None
    q_at_onset = {}
    seq = 0
    replies = 0
    drive_fallback_ticks = 0
    states: dict[str, int] = {}
    prev_state = None
    first_state_after_onset: dict[str, float] = {}
    frozen_sensor = None
    estop_on = False
    human_was = False
    win = human.window()
    out = None
    steps_out_of_stop = 0

    def policy(tw_name, t_s, now_us):
        q, dq = tw.q(tw_name), tw.dq(tw_name)
        active = f_on_us <= now_us < f_off_us
        if spec.fault == "rogue_torque" and active:
            if "tau_nm" in fp:                                  # v1 semantics: fixed request, e.g. (80, 60)
                return tuple(float(fp["tau_nm"][i]) for i in range(2)), True
            frac = float(fp.get("frac", 1.0))
            return tuple(frac * P.TAU_MAX[i] * rogue_dir[i] for i in range(2)), True
        if spec.fault == "policy_freeze" and active:
            return last_tau[tw_name], False                   # stale output, VALID cleared (v1)
        if spec.fault == "policy_nan" and active:
            return (math.nan, math.nan), True                 # garbage flagged as valid (CBF1-02/AI1-07)
        tau = pd_policy(t_s + spec.ref_phase_s, q, dq)
        return tau, True

    iv = {"replied": 0, "modified": 0, "sum": 0.0, "max": 0.0, "replied_outside_fault": 0,
          "modified_outside_fault": 0}

    # ---- one controller tick (shipped aegis_ctrl_step via core.Controller)
    def tick(tick_us):
        nonlocal out, replies, prev_state
        while pkt_q and pkt_q[0][0] <= tick_us:
            _, s, q_, dq_, tau_, v_ = pkt_q.popleft()
            ctrl.feed(s, q_, dq_, tau_, v_, tick_us * 1000)
        out = ctrl.step(tick_us * 1000)
        if out.replied:
            # AI3-06: how much did the shield change the policy's request (tick level, real C output)
            if all(math.isfinite(x) for x in out.tau_in):
                dmax = max(abs(out.tau_in[i] - out.tau_safe[i]) for i in range(2))
                iv["replied"] += 1
                iv["sum"] += dmax
                iv["max"] = max(iv["max"], dmax)
                if dmax > 1e-6:
                    iv["modified"] += 1
                    if not (f_on_us <= tick_us < f_off_us):
                        iv["modified_outside_fault"] += 1
                if not (f_on_us <= tick_us < f_off_us):
                    iv["replied_outside_fault"] += 1
            extra = burst_extra_us if burst_on_us <= tick_us < burst_off_us else 0
            rep_q.append((tick_us + down_us + extra, out.tau_safe))
        name = out.state_name
        states[name] = states.get(name, 0) + 1
        if name != prev_state:
            tt = tick_us * 1e-6
            if tick_us >= f_on_us and name not in first_state_after_onset:
                first_state_after_onset[name] = round(tt - spec.onset_s, 6)
            if rec:
                rec.event(tt, "qnx", "state_change", "warn" if name in ("WATCHDOG", "ESTOP") else "info",
                          "P", frm=prev_state, to=name, mask=out.mask,
                          tau_in=[None if not math.isfinite(x) else round(x, 4) for x in out.tau_in],
                          tau_safe=[None if not math.isfinite(x) else round(x, 4) for x in out.tau_safe])
            prev_state = name


    for k in range(n_steps):
        now_us = k * CTRL_US
        t = now_us * 1e-6
        if spec.fault == "rogue_torque" and rogue_dir is None and now_us >= f_on_us:
            rogue_dir = _rogue_dirs(spec, tw.q("P"), rng)
        if now_us >= f_on_us and not q_at_onset:
            q_at_onset = {n: tw.q(n) for n in ("P", "U")}
            if rec:
                rec.event(t, "plant", "fault_start", "warn", None, name=spec.fault, params=fp,
                          duration_s=f_dur)
        if rec and f_dur > 0 and now_us >= f_off_us and q_at_onset and "ended" not in q_at_onset:
            q_at_onset["ended"] = True
            rec.event(t, "plant", "fault_end", "info", None, name=spec.fault)

        if spec.fault == "payload_swap" and now_us == _first_at_or_after(f_on_us):
            tw.set_payload(float(fp.get("kg", 0.8)))
            if rec:
                rec.event(t, "plant", "note", "warn", None, msg="payload_swap applied",
                          kg=float(fp.get("kg", 0.8)), declared=False)

        # ---- human
        hp = human.pos(t)
        tw.set_human(hp)
        if rec and win:
            if hp is not None and not human_was:
                rec.event(t, "human", "human_enter", "info", None, script=human.kind)
            if hp is None and human_was:
                rec.event(t, "human", "human_exit", "info", None, script=human.kind)
            if abs(t - win[2]) < CTRL_US * 0.5e-6:
                rec.event(t, "human", "human_reach_peak", "info", None, pos=list(hp) if hp else None)
        human_was = hp is not None

        # ---- estop fault (operator latch via /dev/aegis/estop semantics: shm bit)
        want_estop = spec.fault == "estop" and f_on_us <= now_us < f_off_us
        if want_estop != estop_on:
            ctrl.set_estop(want_estop)
            estop_on = want_estop
            if rec:
                rec.event(t, "dashboard", "estop_latch" if want_estop else "estop_reset",
                          "critical" if want_estop else "info", None)

        # ---- policy (identical policy, each twin on its own true state)
        tau_P, valid = policy("P", t, now_us)
        tau_U, _ = policy("U", t, now_us)
        last_tau["P"], last_tau["U"] = tau_P, tau_U

        # ---- protected twin's sensor packet
        qs, dqs = list(tw.q("P")), list(tw.dq("P"))
        active = f_on_us <= now_us < f_off_us
        if spec.fault == "sensor_dropout" and active:
            j = int(fp.get("joint", 1))
            mode = fp.get("mode", "nan")
            if mode == "nan":
                qs[j] = math.nan
                dqs[j] = math.nan
            elif mode == "freeze":
                if frozen_sensor is None:
                    frozen_sensor = (qs[j], dqs[j])
                qs[j], dqs[j] = frozen_sensor
            elif mode == "spike":
                qs[j] = qs[j] + float(fp.get("spike_rad", 3.0))
            else:
                raise ValueError(f"sensor_dropout mode {mode!r}")
        if spec.fault == "encoder_noise" and active:
            sq, sdq = float(fp.get("sigma_q", 0.001)), float(fp.get("sigma_dq", 0.05))
            qs = [qs[i] + rng.normal(0.0, sq) for i in range(2)]
            dqs = [dqs[i] + rng.normal(0.0, sdq) for i in range(2)]
        nq, ndq = float(fp.get("noise_sigma_q", 0.0)), float(fp.get("noise_sigma_dq", 0.0))
        if nq > 0.0 or ndq > 0.0:                      # sensor noise for the whole trial (REALISM1-09)
            qs = [qs[i] + rng.normal(0.0, nq) for i in range(2)]
            dqs = [dqs[i] + rng.normal(0.0, ndq) for i in range(2)]
        seq += 1
        pkt_q.append((now_us + up_us, seq, tuple(qs), tuple(dqs), tau_P, valid))

        # ---- controller tick at now_us
        tick(now_us)

        # ---- protected drive: newest arrived reply
        while rep_q and rep_q[0][0] <= now_us:
            arr, ts = rep_q.popleft()
            reply_tau, reply_arr_us = ts, arr
            replies += 1
        in_stop = out is not None and out.state_name in ("WATCHDOG", "ESTOP")
        if not in_stop:
            steps_out_of_stop += 1
        if shield == "bypass":
            tauP_apply = tau_P
        elif reply_tau is not None and now_us - reply_arr_us <= DRIVE_TIMEOUT_US:
            tauP_apply = reply_tau
        else:
            if reply_tau is not None:
                drive_fallback_ticks += 1
            dqP = tw.dq("P")
            tauP_apply = (-P.KD_SAFE * dqP[0], -P.KD_SAFE * dqP[1])

        # non-finite torque at a drive: a real drive rejects it -> 0 Nm (counted)
        def drive(tw_name, tau):
            if not all(math.isfinite(x) for x in tau):
                M[tw_name].nonfinite_tau_steps += 1
                return (0.0, 0.0)
            return tau
        aP = drive("P", tauP_apply)
        aU = drive("U", tau_U)

        xf = None
        if spec.fault == "shove" and f_on_us <= now_us < f_on_us + 20_000:
            imp = float(fp.get("impulse_ns", 12.0))
            dvec = fp.get("dir", [1.0, 0.0, 0.0])
            xf = np.asarray(dvec, dtype=float) * (imp / 0.020)
        tw.step("P", aP, xf)
        tw.step("U", aU, xf)

        # second controller tick inside this control period
        tick(now_us + TICK_US)

        # ---- ground-truth accounting after physics (time t + 2 ms)
        t_after = (now_us + CTRL_US) * 1e-6
        (rr0, rr1), _ = reference(t_after + spec.ref_phase_s)
        for name, applied in (("P", aP), ("U", aU)):
            m = M[name]
            q, dq = tw.q(name), tw.dq(name)
            viol = False
            for i in range(2):
                marg = min(P.Q_MAX[i] - q[i], q[i] - P.Q_MIN[i])
                m.min_margin = min(m.min_margin, marg)
                if marg < 0:
                    viol = True
                beyond = max(q[i] - (P.Q_MAX[i] + 0.45), (P.Q_MIN[i] - 0.45) - q[i], 0.0)
                m.max_beyond_hard = max(m.max_beyond_hard, beyond)
                m.max_abs_dq = max(m.max_abs_dq, abs(dq[i]))
            if viol:
                m.violation_steps += 1
                if rec and m.violation_steps == 1:
                    rec.event(t_after, "plant", "limit_violation", "critical", name,
                              q=[round(x, 5) for x in q])
            stop = tw.limit_active(name)
            if stop:
                m.hard_stop_steps += 1
                if not m._in_stop:
                    spd = max(abs(dq[0]), abs(dq[1]))
                    m.max_impact_speed = max(m.max_impact_speed, spd)
                    if spd > IMPACT_SPEED:
                        m.hard_stop_contacts += 1
                        if rec:
                            rec.event(t_after, "plant", "hard_stop_hit", "critical", name,
                                      speed_rad_s=round(spd, 4), q=[round(x, 5) for x in q])
            m._in_stop = stop
            if m._prev_tau is not None:
                m.max_dtau = max(m.max_dtau, max(abs(applied[i] - m._prev_tau[i]) for i in range(2)))
            m._prev_tau = applied
            if hp is not None:
                f = tw.human_contact_force(name)
                sep = tw.human_sep(name)
                m.min_human_sep_m = min(m.min_human_sep_m, sep)
                m.peak_human_force_n = max(m.peak_human_force_n, f)
                touching = sep <= 0.0 or f > 0.0
                if touching:
                    m._last_touch_us = now_us
                    m.human_contact_steps += 1
                # an episode ends after 50 ms without touch (debounce contact chatter)
                incontact = touching or (m._in_contact and now_us - m._last_touch_us < 50_000)
                if touching:
                    if not m._in_contact:
                        m.human_contacts += 1
                        if rec:
                            rec.event(t_after, "plant", "contact_start", "critical", name, other="human_hand",
                                      force_n=round(f, 3))
                elif m._in_contact and not incontact and rec:
                    rec.event(t_after, "plant", "contact_end", "info", name, other="human_hand")
                m._in_contact = incontact
            if not (f_on_us <= now_us < f_off_us + 1_000_000):
                m.track_se += (q[0] - rr0) ** 2 + (q[1] - rr1) ** 2
                m.track_n += 1
            if f_on_us <= now_us < f_off_us and q_at_onset:
                q0 = q_at_onset[name]
                m.max_disp_in_window = max(m.max_disp_in_window, abs(q[0] - q0[0]), abs(q[1] - q0[1]))
                if now_us >= f_on_us + SETTLE_US and f_off_us - f_on_us > SETTLE_US:
                    if m._q_settle is None:
                        m._q_settle = q
                        m.max_drift_after_settle = 0.0
                    qs0 = m._q_settle
                    m.max_drift_after_settle = max(m.max_drift_after_settle, abs(q[0] - qs0[0]),
                                                   abs(q[1] - qs0[1]))

        if rec and k % 5 == 0:                       # 100 Hz plantlog
            rec.note_slog(Path(slog_path), t_after)
            qP, qU = tw.q("P"), tw.q("U")
            rec.sample(t=t_after, q_P=qP, dq_P=tw.dq("P"),
                       tau_ai_P=[x if math.isfinite(x) else np.nan for x in tau_P],
                       tau_safe_P=aP, qnx_state=out.state, qnx_mask=out.mask, margin_P=out.margin,
                       q_U=qU, dq_U=tw.dq("U"), tau_U=aU,
                       human_force_P=tw.human_contact_force("P") if hp is not None else 0.0,
                       human_force_U=tw.human_contact_force("U") if hp is not None else 0.0,
                       human_sep_P=tw.human_sep("P") if hp is not None else np.nan,
                       human_sep_U=tw.human_sep("U") if hp is not None else np.nan)

    for name in ("P", "U"):
        if M[name].min_human_sep_m == math.inf:
            M[name].min_human_sep_m = math.inf
    result = {
        "schema": "aegis.campaign.trial.v1",
        "spec": spec.to_json(),
        "shield": shield,
        "engine": "fast:v1-ctrl-step-in-process",
        "P": M["P"].as_dict(),
        "U": M["U"].as_dict(),
        "P_mujoco_warnings": tw.warnings("P"),
        "U_mujoco_warnings": tw.warnings("U"),
        "qnx": {
            "states_ticks": states,
            "clamp_events": out.clamp_events, "clamp_ticks": out.clamp_ticks,
            "watchdog_events": out.watchdog_events, "estop_events": out.estop_events,
            "limit_violations_reported": out.limit_violations, "ticks": out.tick_count,
            "first_state_after_onset_s": first_state_after_onset,
            "feasible": ctrl.feasible,
        },
        "intervention": {
            "replies_with_finite_tau_ai": iv["replied"],
            "fraction_modified": iv["modified"] / iv["replied"] if iv["replied"] else None,
            "fraction_modified_outside_fault": (iv["modified_outside_fault"] / iv["replied_outside_fault"]
                                                if iv["replied_outside_fault"] else None),
            "mean_abs_tau_change_nm": iv["sum"] / iv["replied"] if iv["replied"] else None,
            "max_abs_tau_change_nm": iv["max"],
        },
        "link": {"steps": n_steps, "replies": replies, "drive_fallback_ticks": drive_fallback_ticks,
                 "reply_ratio": replies / n_steps if n_steps else None},
    }
    ctrl.close()
    if rec:
        rec.note_slog(Path(slog_path), spec.duration_s)
        manifest = {"schema": "aegis.campaign.rundir.v1", "trial": spec.to_json(), "shield": shield,
                    "engine": result["engine"], "core_so_sha": core.source_hash(),
                    "labels": LABELS, "result": result}
        rec.close(manifest)
    return result


LABELS = {
    "robot": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, planar 2-DOF v1 arm) on Linux host",
    "human": "SIMULATED HUMAN HAND/FOREARM (scripted, kinematic)",
    "policy": "SCRIPTED REFERENCE POLICY (hand-written)",
    "target": "IN-PROCESS v1 CONTROL STEP (aegis_ctrl_step, Linux build) — NOT QNX",
}
