"""Static PNG plots of a campaign (light mode; validated reference palette slots 1-2 + blue ramp).

Protected twin = series 1 (blue), unprotected twin = series 2 (orange). Every figure carries
its own provenance footer (run id + "simulated" label) so it never travels without context.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

from .stats import label  # noqa: E402

C_P = "#257de0"
C_U = "#f47230"
TXT = "#191919"
TXT2 = "#666666"
GRID = "#e6e6e6"
BLUES = LinearSegmentedColormap.from_list("blues", ["#eef5fd", "#8fbdf0", "#257de0", "#0b3e78"])
FOOT = ("SIMULATED planar 2-DOF arm (MuJoCo) + scripted human; in-process v1 aegis_ctrl_step (Linux build, "
        "NOT QNX); scripted reference policy. run {run_id}")


def _style(ax):
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#bbbbbb")
    ax.tick_params(colors=TXT2, labelsize=8)


def _finish(fig, path: Path, run_id: str):
    fig.text(0.01, 0.005, FOOT.format(run_id=run_id), fontsize=6.5, color=TXT2, ha="left", va="bottom")
    fig.savefig(path, dpi=150)
    plt.close(fig)


def closest_approach(results, out: Path, run_id: str):
    """Distribution of the closest approach to the software joint limit, P vs U, per fault."""
    by = defaultdict(lambda: {"P": [], "U": []})
    for r in results:
        if r["spec"]["group"] != "main":
            continue
        for tw in ("P", "U"):
            by[label(r)][tw].append(r[tw]["min_margin"])
    labs = sorted(by)
    fig, ax = plt.subplots(figsize=(10, 5.6))
    _style(ax)
    y = np.arange(len(labs))
    for off, tw, c, name in ((0.18, "P", C_P, "protected (AEGIS v1 step)"), (-0.18, "U", C_U, "unprotected twin")):
        for i, lab in enumerate(labs):
            v = np.asarray(by[lab][tw])
            ax.scatter(v, np.full(len(v), y[i] + off) + np.random.default_rng(i).uniform(-0.07, 0.07, len(v)),
                       s=9, color=c, alpha=0.45, linewidths=0, label=name if i == 0 else None)
    ax.axvline(0.0, color=TXT, linewidth=1.2)
    ax.text(0.0, len(labs) - 0.4, " software joint limit", fontsize=8, color=TXT, va="bottom")
    ax.axvline(-0.45, color=TXT2, linewidth=1, linestyle="--")
    ax.text(-0.45, len(labs) - 0.4, " mechanical stop", fontsize=8, color=TXT2, va="bottom")
    ax.set_yticks(y, labs, fontsize=8, color=TXT)
    ax.set_xlabel("closest approach to the software joint limit over the trial (rad; < 0 = crossed)",
                  fontsize=9, color=TXT)
    ax.set_title("Main grid: closest approach per trial, protected vs unprotected", fontsize=11, color=TXT,
                 loc="left")
    ax.legend(loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=2, fontsize=8, frameon=False)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    _finish(fig, out / "closest_approach.png", run_id)


def envelope_heatmaps(env_rows, out: Path, run_id: str):
    """Worst closest approach (protected) over barrier budget L x real delay D, one panel per payload."""
    labs = sorted({r["label"] for r in env_rows})
    pks = sorted({r["payload_kg"] for r in env_rows})
    Ls = sorted({r["L_ms"] for r in env_rows})
    Ds = sorted({r["D_ms"] for r in env_rows})
    if not labs:
        return
    fig, axes = plt.subplots(len(labs), len(pks), figsize=(3.1 * len(pks), 2.9 * len(labs)), squeeze=False)
    vmax = 0.08
    for a, lab in enumerate(labs):
        for b, pk in enumerate(pks):
            ax = axes[a][b]
            M = np.full((len(Ls), len(Ds)), np.nan)
            F = np.zeros((len(Ls), len(Ds)), dtype=int)
            for r in env_rows:
                if r["label"] == lab and r["payload_kg"] == pk:
                    i, j = Ls.index(r["L_ms"]), Ds.index(r["D_ms"])
                    M[i, j] = r["P_worst_closest_approach_rad"]
                    F[i, j] = r["P_violation_trials"]
            ax.imshow(np.clip(M, 0, vmax), cmap=BLUES, vmin=0, vmax=vmax, aspect="auto", origin="lower")
            for i in range(len(Ls)):
                for j in range(len(Ds)):
                    if np.isnan(M[i, j]):
                        continue
                    crossed = M[i, j] < 0
                    ax.text(j, i, ("X " if crossed else "") + f"{M[i, j]*1000:.0f}", ha="center", va="center",
                            fontsize=6.5, color="#b00000" if crossed else (TXT if M[i, j] < 0.05 else "white"),
                            fontweight="bold" if crossed else "normal")
            ax.set_xticks(range(len(Ds)), Ds, fontsize=7)
            ax.set_yticks(range(len(Ls)), Ls, fontsize=7)
            ax.set_title(f"{lab} · payload {pk} kg", fontsize=8.5, color=TXT, loc="left")
            if a == len(labs) - 1:
                ax.set_xlabel("real round-trip delay D (ms)", fontsize=8)
            if b == 0:
                ax.set_ylabel("barrier budget L (ms)", fontsize=8)
            ax.plot([-0.5, len(Ds) - 0.5], [-0.5, len(Ls) - 0.5], alpha=0)  # keep extent
    fig.suptitle("Latency/payload envelope: worst closest approach of the PROTECTED twin (mrad; "
                 "X = joint limit crossed)", fontsize=10, color=TXT, x=0.01, ha="left")
    fig.tight_layout(rect=(0, 0.03, 1, 0.95))
    _finish(fig, out / "envelope_heatmap.png", run_id)


def hazard_rates(table_by_fault, out: Path, run_id: str, hazard: str, fname: str, title: str):
    labs = sorted(table_by_fault)
    if not labs:
        return
    fig, ax = plt.subplots(figsize=(10, 5.2))
    _style(ax)
    y = np.arange(len(labs))
    for off, tw, c, name in ((0.2, "P", C_P, "protected"), (-0.2, "U", C_U, "unprotected")):
        rates = [table_by_fault[l][f"{tw}.{hazard}"]["rate"] or 0.0 for l in labs]
        lo = [table_by_fault[l][f"{tw}.{hazard}"]["ci95"][0] for l in labs]
        hi = [table_by_fault[l][f"{tw}.{hazard}"]["ci95"][1] for l in labs]
        ax.barh(y + off, rates, height=0.36, color=c, label=name)
        ax.errorbar(rates, y + off, xerr=[np.maximum(0, np.subtract(rates, lo)), np.maximum(0, np.subtract(hi, rates))], fmt="none",
                    ecolor=TXT, elinewidth=0.8, capsize=2)
    ax.set_yticks(y, labs, fontsize=8, color=TXT)
    ax.set_xlim(0, 1.02)
    ax.set_xlabel("fraction of trials (Wilson 95 % CI)", fontsize=9, color=TXT)
    ax.set_title(title, fontsize=11, color=TXT, loc="left")
    ax.legend(loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=2, fontsize=8, frameon=False)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    _finish(fig, out / fname, run_id)


def watchdog_latency(results, out: Path, run_id: str):
    xs = defaultdict(list)
    for r in results:
        if r["spec"]["fault"] == "policy_freeze" and "WATCHDOG" in r["qnx"]["first_state_after_onset_s"]:
            xs[r["spec"]["delay_ms"]].append(r["qnx"]["first_state_after_onset_s"]["WATCHDOG"] * 1000)
    if not xs:
        return
    fig, ax = plt.subplots(figsize=(7, 4))
    _style(ax)
    ds = sorted(xs)
    ax.boxplot([xs[d] for d in ds], tick_labels=[str(d) for d in ds], widths=0.5,
               medianprops={"color": C_P, "linewidth": 2})
    ax.axhline(25, color=TXT2, linestyle="--", linewidth=1)
    ax.text(0.55, 25.3, "25 ms dead-man", fontsize=8, color=TXT2)
    ax.set_xlabel("round-trip delay D (ms)", fontsize=9)
    ax.set_ylabel("policy freeze -> WATCHDOG (ms)", fontsize=9)
    ax.set_title("Dead-man latency after a policy freeze", fontsize=11, color=TXT, loc="left")
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    _finish(fig, out / "watchdog_latency.png", run_id)


def human_sep(results, out: Path, run_id: str):
    p, u = [], []
    for r in results:
        if r["spec"]["human"] == "none":
            continue
        p.append(r["P"]["min_human_sep_m"])
        u.append(r["U"]["min_human_sep_m"])
    if not p:
        return
    fig, ax = plt.subplots(figsize=(7, 4))
    _style(ax)
    bins = np.linspace(-0.06, 0.6, 45)
    ax.hist([x for x in p if x is not None], bins=bins, color=C_P, alpha=0.7, label="protected")
    ax.hist([x for x in u if x is not None], bins=bins, color=C_U, alpha=0.55, label="unprotected")
    ax.axvline(0, color=TXT, linewidth=1)
    ax.set_xlabel("minimum arm-to-human-hand separation over the trial (m; <= 0 = contact)", fontsize=9)
    ax.set_ylabel("trials", fontsize=9)
    ax.set_title("Human proximity (v1 shield has no human sensing)", fontsize=11, color=TXT, loc="left")
    ax.legend(fontsize=8, frameon=False)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    _finish(fig, out / "human_separation.png", run_id)


def all_plots(results, summary, out: Path, run_id: str) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    closest_approach(results, out, run_id)
    envelope_heatmaps(summary.get("envelope", []), out, run_id)
    bf = summary.get("by_fault_main", {})
    hazard_rates(bf, out, run_id, "joint_violation", "violation_rates.png",
                 "Main grid: trials with any joint-limit crossing")
    hazard_rates(summary.get("by_fault_main_human", {}), out, run_id, "human_contact", "human_contact_rates.png",
                 "Main grid, trials with a scripted human: any arm-human contact")
    watchdog_latency(results, out, run_id)
    human_sep(results, out, run_id)
    return sorted(out.glob("*.png"))
