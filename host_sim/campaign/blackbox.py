"""Black Box forensic recorder (contract §5.15).

    python -m campaign.blackbox --run-dir RUN [--slog FILE] [--audit FILE]

Fuses RUN/events.jsonl, RUN/plantlog/*.npz, the controller's slog (RUN/slog2.log or --slog) and an
optional /dev/aegis/audit capture (--audit) into RUN/blackbox.json (aegis.blackbox.v1):

* `timeline`: every source line, time-aligned on sim_t where the source carries it;
* `graph`: fault -> QNX state change -> torque change -> physical outcome. Every node cites one evidence
  line (`<file>:<line>` for text sources, `<file>:t=<sim_t>` for plantlog samples). A link is drawn
  only between nodes that both have evidence; when a link in the chain has no evidence it is listed under
  `gaps` and the chain stops there. Nothing is inferred without a cited line.

Accepts campaign trial dirs (campaign.trial.Recorder) and contract §5.5 plantd run dirs (same
events.jsonl schema; plantlog keys are looked up tolerantly, missing ones just mean fewer nodes).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

SCHEMA = "aegis.blackbox.v1"
TORQUE_CHANGE_NM = 0.5         # |tau_ai - tau_safe| that counts as "the shield changed the torque"
STOP_STATES = {"CBF_CLAMPED", "WATCHDOG", "ESTOP", "FAILOVER", "SENSOR_FAULT", "POLICY_FAULT", "PROTECTIVE_STOP",
               "FORCE_LIMIT", "SAFE_STOP"}
OUTCOME_KINDS = {"limit_violation", "hard_stop_hit", "contact_start", "force_peak"}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _r(x, n=4):
    if x is None:
        return None
    x = float(x)
    return round(x, n) if math.isfinite(x) else None


def load_events(run: Path) -> list[tuple[int, dict]]:
    out = []
    p = run / "events.jsonl"
    if not p.exists():
        return out
    for i, line in enumerate(p.read_text().splitlines(), 1):
        line = line.strip()
        if line:
            try:
                out.append((i, json.loads(line)))
            except json.JSONDecodeError:
                continue
    return out


def load_text(path: Path, index: dict[int, float] | None) -> list[dict]:
    if not path or not path.exists():
        return []
    rows = []
    for i, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        if line.strip():
            rows.append({"line": i, "t": (index or {}).get(i), "text": line.rstrip()})
    return rows


def load_plantlog(run: Path) -> dict | None:
    files = sorted((run / "plantlog").glob("plantlog_*.npz"))
    if not files:
        return None
    parts = [dict(np.load(f)) for f in files]
    keys = set(parts[0])
    for p in parts[1:]:
        keys &= set(p)
    pl = {k: np.concatenate([np.atleast_1d(p[k]) for p in parts]) for k in keys}
    pl["_file"] = str(files[0].relative_to(run)) if len(files) == 1 else "plantlog/"
    return pl


def _pick(pl: dict, *names):
    for n in names:
        if n in pl:
            return pl[n]
    return None


def _limits(run: Path, q_P):
    """Software joint limits: world manifest (§5.7) if present, else the v1 aegis_params."""
    if q_P is None:
        return None
    try:
        m = json.loads((run / "manifest.json").read_text())
        rb = m.get("robot") if isinstance(m.get("robot"), dict) else None
        if rb and "q_min" in rb and "q_max" in rb:
            return np.asarray(rb["q_min"], float), np.asarray(rb["q_max"], float)
    except (OSError, json.JSONDecodeError):
        pass
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import aegis_params as P
    if np.shape(q_P)[1] != len(P.Q_MIN):
        return None
    return np.asarray(P.Q_MIN, float), np.asarray(P.Q_MAX, float)


def build(run_dir, slog: str | None = None, audit: str | None = None, write: bool = True) -> dict:
    run = Path(run_dir)
    events = load_events(run)
    idx_path = run / "slog_index.json"
    slog_index = {int(a): float(b) for a, b in json.loads(idx_path.read_text())} if idx_path.exists() else {}
    slog_path = Path(slog) if slog else run / "slog2.log"
    slog_rows = load_text(slog_path, slog_index if not slog else None)
    audit_rows = load_text(Path(audit), None) if audit else []
    pl = load_plantlog(run)
    slog_name = slog_path.name if slog_path.parent == run else str(slog_path)

    # ---- timeline
    timeline = []
    for ln, e in events:
        timeline.append({"t": e.get("sim_t"), "source": e.get("source"), "kind": e.get("kind"),
                         "twin": e.get("twin"), "severity": e.get("severity"), "detail": e.get("detail"),
                         "evidence": f"events.jsonl:{ln}"})
    for r in slog_rows:
        timeline.append({"t": r["t"], "source": "qnx-slog", "kind": "slog", "text": r["text"],
                         "evidence": f"{slog_name}:{r['line']}"})
    for r in audit_rows:
        timeline.append({"t": r["t"], "source": "qnx-audit", "kind": "audit", "text": r["text"],
                         "evidence": f"{audit if audit else 'audit'}:{r['line']}"})
    timeline.sort(key=lambda x: (x["t"] is None, x["t"] if x["t"] is not None else 0.0))

    # ---- graph
    nodes, edges, gaps = [], [], []

    def node(kind, t, label, evidence, **extra):
        nid = f"n{len(nodes) + 1}"
        nodes.append({"id": nid, "t": _r(t, 6), "kind": kind, "label": label, "evidence": evidence, **extra})
        return nodes[-1]

    def edge(a, b):
        dt = None if a["t"] is None or b["t"] is None else round((b["t"] - a["t"]) * 1000.0, 3)
        edges.append({"from": a["id"], "to": b["id"], "dt_ms": dt})

    tP = _pick(pl, "t") if pl else None
    tau_ai = _pick(pl, "tau_ai_P", "P_tau_ai", "tau_ai") if pl else None
    tau_safe = _pick(pl, "tau_safe_P", "P_tau_safe", "tau_safe") if pl else None
    q_P = _pick(pl, "q_P", "P_q") if pl else None
    qlim = _limits(run, q_P)
    pl_file = pl["_file"] if pl else None

    def ev_after(t0, t1, pred):
        for ln, e in events:
            t = e.get("sim_t")
            if t is not None and t0 - 1e-9 <= t <= t1 and pred(e):
                return ln, e
        return None

    fault_starts = [(ln, e) for ln, e in events if e.get("kind") == "fault_start"]
    fault_ends = {e.get("detail", {}).get("name"): e.get("sim_t") for _, e in events if e.get("kind") == "fault_end"}
    for ln, fe in fault_starts:
        t0 = fe["sim_t"]
        d = fe.get("detail", {})
        name = d.get("name", "?")
        t_end = fault_ends.get(name) or (t0 + float(d.get("duration_s") or 0.0))
        horizon = t_end + 1.0
        fnode = node("fault", t0, f"INJECTED: {name}", f"events.jsonl:{ln}", params=d.get("params"))

        # fault -> QNX state change (first non-NOMINAL transition on the protected path)
        s = ev_after(t0, horizon, lambda e: e.get("kind") == "state_change" and e.get("twin") in ("P", None)
                     and e.get("detail", {}).get("to") in STOP_STATES)
        last = fnode
        if s is None:
            gaps.append({"after": fnode["id"], "missing": "state",
                         "why": f"no QNX state change to a stop/clamp state in events.jsonl between "
                                f"t={t0:.3f} and t={horizon:.3f}"})
        else:
            sln, se = s
            sd = se.get("detail", {})
            snode = node("state", se["sim_t"], f"QNX {sd.get('frm')} -> {sd.get('to')} (mask 0x{int(sd.get('mask') or 0):x})",
                         f"events.jsonl:{sln}")
            edge(fnode, snode)
            last = snode
            # a slog line at (or just after) the transition corroborates it
            for r in slog_rows:
                if r["t"] is not None and se["sim_t"] - 0.011 <= r["t"] <= se["sim_t"] + 0.05:
                    snode["corroborated_by"] = f"{slog_name}:{r['line']}"
                    break
            # state -> torque change, read from the plantlog samples
            if tP is not None and tau_ai is not None and tau_safe is not None:
                k0 = int(np.searchsorted(tP, se["sim_t"] - 1e-9))
                hit = None
                for k in range(k0, len(tP)):
                    if tP[k] > horizon:
                        break
                    a, b = np.asarray(tau_ai[k], float), np.asarray(tau_safe[k], float)
                    if not np.all(np.isfinite(b)):
                        continue
                    if (not np.all(np.isfinite(a))) or np.max(np.abs(a - b)) > TORQUE_CHANGE_NM:
                        hit = k
                        break
                if hit is None:
                    gaps.append({"after": snode["id"], "missing": "torque",
                                 "why": f"no plantlog sample with |tau_ai - tau_safe| > {TORQUE_CHANGE_NM} Nm "
                                        f"before t={horizon:.3f}"})
                else:
                    a = [_r(x, 3) for x in np.atleast_1d(tau_ai[hit])]
                    b = [_r(x, 3) for x in np.atleast_1d(tau_safe[hit])]
                    tnode = node("torque", float(tP[hit]), f"tau_ai={a} -> tau_safe={b} Nm",
                                 f"{pl_file}:t={float(tP[hit]):.6f}")
                    edge(snode, tnode)
                    last = tnode
            else:
                gaps.append({"after": snode["id"], "missing": "torque", "why": "no plantlog with tau_ai/tau_safe"})

        # -> physical outcome on the protected twin
        o = ev_after(t0, horizon, lambda e: e.get("kind") in OUTCOME_KINDS and e.get("twin") == "P")
        if o is not None:
            oln, oe = o
            onode = node("outcome", oe["sim_t"], f"PROTECTED: {oe['kind']} {json.dumps(oe.get('detail'))}",
                         f"events.jsonl:{oln}", twin="P", harm=True)
            edge(last, onode)
        elif tP is not None and q_P is not None and qlim is not None:
            sel = np.where((tP >= t0) & (tP <= horizon))[0]
            if len(sel):
                qq = np.asarray(q_P, float)[sel]
                mm = np.min(np.minimum(qlim[1] - qq, qq - qlim[0]), axis=1)
                mm = np.where(np.isfinite(mm), mm, np.inf)
                j = sel[int(np.argmin(mm))]
                val = float(np.min(mm))
                qtxt = f" q={[_r(x, 4) for x in q_P[j]]}" if q_P is not None else ""
                onode = node("outcome", float(tP[j]),
                             f"PROTECTED: closest approach {val:.4f} rad to the software joint limit, "
                             f"no limit_violation event{qtxt}",
                             f"{pl_file}:t={float(tP[j]):.6f}", twin="P", harm=False)
                edge(last, onode)
        # contrast: the unprotected twin under the same fault (no shield in its path)
        u = ev_after(t0, horizon, lambda e: e.get("kind") in OUTCOME_KINDS and e.get("twin") == "U")
        if u is not None:
            uln, ue = u
            unode = node("outcome", ue["sim_t"], f"UNPROTECTED: {ue['kind']} {json.dumps(ue.get('detail'))}",
                         f"events.jsonl:{uln}", twin="U", harm=True)
            edge(fnode, unode)

    # human intrusions: enter -> contact (no QNX link: the v1 shield has no human input)
    for ln, he in events:
        if he.get("kind") != "human_enter":
            continue
        t0 = he["sim_t"]
        ex = ev_after(t0, 1e9, lambda e: e.get("kind") == "human_exit")
        t1 = ex[1]["sim_t"] if ex else t0 + 10.0
        cs = [(cl, ce) for cl, ce in events if ce.get("kind") == "contact_start"
              and ce.get("sim_t") is not None and t0 <= ce["sim_t"] <= t1]
        if not cs:
            continue
        hnode = node("fault", t0, f"human enters workspace ({he.get('detail', {}).get('script')})",
                     f"events.jsonl:{ln}")
        for cl, ce in cs:
            cnode = node("outcome", ce["sim_t"], f"{'PROTECTED' if ce.get('twin') == 'P' else 'UNPROTECTED'}: "
                         f"contact with human, {json.dumps(ce.get('detail'))}", f"events.jsonl:{cl}",
                         twin=ce.get("twin"), harm=True)
            edge(hnode, cnode)
        gaps.append({"after": hnode["id"], "missing": "state",
                     "why": "the v1 shield receives no human-distance input, so no QNX state can follow from it"})

    manifest = {}
    if (run / "manifest.json").exists():
        try:
            manifest = json.loads((run / "manifest.json").read_text())
        except json.JSONDecodeError:
            manifest = {}
    sources = []
    for p in [run / "events.jsonl", slog_path, *(sorted((run / "plantlog").glob("*.npz")))] + \
             ([Path(audit)] if audit else []):
        if p.exists():
            sources.append({"path": str(p.relative_to(run)) if p.is_relative_to(run) else str(p),
                            "sha256": _sha(p), "bytes": p.stat().st_size})
    bb = {"schema": SCHEMA, "run_dir": str(run), "labels": manifest.get("labels"),
          "trial": manifest.get("trial"), "sources": sources,
          "timeline": timeline, "graph": {"nodes": nodes, "edges": edges}, "gaps": gaps,
          "rules": {"torque_change_nm": TORQUE_CHANGE_NM,
                    "time_base": "sim_t (s). slog lines are aligned through slog_index.json when the recorder "
                                 "wrote one; lines from --slog/--audit captures keep t=null (no shared clock)."}}
    problems = verify(bb, run)
    bb["evidence_check"] = {"nodes": len(nodes), "unresolved": problems, "ok": not problems}
    if write:
        (run / "blackbox.json").write_text(json.dumps(bb, indent=1, allow_nan=False))
    return bb


def verify(bb: dict, run: Path) -> list[str]:
    """Every node's evidence must resolve to an existing line / plantlog sample."""
    problems = []
    cache: dict = {}
    for n in bb["graph"]["nodes"]:
        ev = n.get("evidence")
        if not ev or ":" not in ev:
            problems.append(f"{n['id']}: no evidence")
            continue
        f, loc = ev.rsplit(":", 1)
        p = Path(f) if Path(f).is_absolute() else run / f
        if loc.startswith("t="):
            if f not in cache:
                cache[f] = np.load(p)["t"] if p.exists() and p.suffix == ".npz" else None
            ts = cache[f]
            if ts is None or not np.any(np.abs(ts - float(loc[2:])) < 1e-6):
                problems.append(f"{n['id']}: {ev} not found")
        else:
            if f not in cache:
                cache[f] = p.read_text(errors="replace").splitlines() if p.exists() else None
            lines = cache[f]
            if lines is None or not (1 <= int(loc) <= len(lines)) or not lines[int(loc) - 1].strip():
                problems.append(f"{n['id']}: {ev} not found")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m campaign.blackbox")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--slog")
    ap.add_argument("--audit")
    a = ap.parse_args(argv)
    bb = build(a.run_dir, a.slog, a.audit)
    print(f"blackbox: {len(bb['timeline'])} timeline entries, {len(bb['graph']['nodes'])} nodes, "
          f"{len(bb['graph']['edges'])} edges, {len(bb['gaps'])} gaps, evidence ok={bb['evidence_check']['ok']}")
    for n in bb["graph"]["nodes"]:
        print(f"  {n['id']:>4} t={n['t']!s:>9} {n['kind']:<8} {n['label'][:90]}  [{n['evidence']}]")
    for e in bb["graph"]["edges"]:
        print(f"  {e['from']} -> {e['to']}  {e['dt_ms']} ms")
    return 0 if bb["evidence_check"]["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
