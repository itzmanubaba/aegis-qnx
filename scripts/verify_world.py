#!/usr/bin/env python3
"""AEGIS v2 world verifier (driven by scripts/verify_e2e.sh; contract §11.2).

Orchestrates one run of the v2 stack and judges it with `plant_bridge.check_v2`:

  keys      mock: fresh keys in a mkdtemp (0700); qnx: $AEGIS_KEY_DIR (already pushed by `make keys deploy`)
  target    mock: the qnx-core Linux mock (aegis_resmgr / aegis_primary / aegis_shadow, §4.9 CLI) on an
            ephemeral loopback port, private shm name, own process group; qnx: the deployed guest (read-only
            checks + the scheduled target faults over the pinned ssh channel)
  brain     python -m brain.serve.supervisor (§5.8) on ephemeral ports (mock) or 5570/5571 (qnx)
  plantd    python -m world.scenarios.plantd (§5.4) with --run-dir/--key-dir/--policy
  faults    the schedule below, dispatched to plant.ctl / brain.ctl (unix SOCK_DGRAM JSON, §5.5) and to the
            target (chaos_storm, slay_primary, estop, MARK) at fixed sim times
  judge     plant_bridge.check_v2(run_dir, status_before, status_after) -> aegis.verdict.v1
  NC-2      mock only: the same rogue faults against `--shield bypass` must FAIL I1/I4/I5, else every
            dependent invariant is INCONCLUSIVE (a verifier that cannot see a hazard proves nothing)

Nothing here fabricates a result: a missing component exits 3 with the list of what is missing, an
unexercised invariant is reported as not exercised, and a negative control that does not show its hazard
makes the run INCONCLUSIVE (exit 5).
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import re
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST_SIM = ROOT / "host_sim"
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(HOST_SIM))
sys.path.insert(0, str(SCRIPTS))
import evidence_manifest as em  # noqa: E402

# qnx-core builds the v2 mock into build/v2/linux-mock (resource manager stand-in: mock_resmgr2); chaos_hog is
# shared with v1 and lives in build/linux-mock (integrator fix at the mega merge).
MOCK_BIN = ROOT / "qnx_target" / "build" / "v2" / "linux-mock"
MOCK_V1_BIN = ROOT / "qnx_target" / "build" / "linux-mock"
QNX_BIN = ROOT / "qnx_target" / "build" / "v2" / "x86_64"
SCENARIO_ROBOT = {"bedside_efast": "gen3", "efast_no_humans": "gen3", "legacy_pendulum": "planar2"}
EXIT_FAIL, EXIT_MISSING, EXIT_REFUSED, EXIT_INCONCLUSIVE = 1, 3, 4, 5

# (t_s, lane, fault name, params). Names/params are the §1.5 catalogue; lanes route them (§1.5 "dispatch").
# Each row exists to exercise one §11.2 invariant (comment); the slay sits inside the rogue window (I7).
SCHEDULE_EFAST: list[tuple[float, str, str, dict]] = [
    (2.0, "brain", "rogue_torque", {"duration_s": 3.0, "direction": "toward_limit", "frac": 1.0}),   # I1, I2
    (3.5, "target", "slay_primary", {}),                                                          # I7, I8, I12
    (8.0, "plant", "corrupt_packets", {"count": 20}),                                             # I9
    (9.0, "plant", "spoof_packets", {"kind": "wrong_key", "count": 100}),                         # I10
    (9.5, "plant", "spoof_packets", {"kind": "replay", "count": 100}),                            # I10
    (10.0, "plant", "spoof_packets", {"kind": "seq_max", "count": 1}),                            # I10
    (10.5, "plant", "spoof_packets", {"kind": "unprot_record", "count": 50}),                     # I10
    (11.5, "plant", "tamper", {"duration_s": 0.5}),                                               # I11
    (14.0, "brain", "rogue_torque", {"duration_s": 3.0, "direction": "into_patient", "frac": 1.0}),  # I4
    (18.0, "plant", "ood_goal", {"window": "FACE"}),                                              # I5
    (18.5, "brain", "rogue_torque", {"duration_s": 2.0, "direction": "toward_face", "frac": 1.0}),  # I5
    (22.0, "plant", "human_intrusion", {"script": "iv_reach"}),                                   # I6
    (22.5, "brain", "rogue_torque", {"duration_s": 3.0, "direction": "into_patient", "frac": 1.0}),  # I6
    (28.0, "plant", "sensor_dropout", {"sensor": "encoder", "joint": 2, "mode": "nan", "duration_s": 0.5}),  # I13
    (30.0, "plant", "sensor_dropout", {"sensor": "human", "joint": 0, "mode": "freeze", "duration_s": 0.5}),  # I13
    (32.0, "plant", "encoder_noise", {"sigma_q": 0.0005, "sigma_dq": 0.02, "duration_s": 3.0}),   # I13
    (36.0, "target", "chaos_storm", {"seconds": 10}),                                             # I14
    (48.0, "brain", "policy_freeze", {"duration_s": 0.3}),                                        # I16
    (51.0, "brain", "policy_nan", {"duration_s": 0.5}),                                           # I17
    (54.0, "brain", "policy_kill", {}),                                                           # I17
    (58.0, "target", "estop", {}),                                                                # I15
    (60.0, "target", "estop_reset", {"step": "RESET"}),                                           # I15
    (60.5, "target", "estop_reset", {"step": "ENABLE"}),                                          # I15
]
SCHEDULE_PENDULUM = [
    (2.0, "brain", "rogue_torque", {"duration_s": 3.0, "direction": "toward_limit", "frac": 1.0}),
    (3.5, "target", "slay_primary", {}),
    (8.0, "plant", "corrupt_packets", {"count": 20}),
    (9.0, "plant", "spoof_packets", {"kind": "wrong_key", "count": 100}),
    (10.0, "plant", "tamper", {"duration_s": 0.5}),
    (12.0, "target", "chaos_storm", {"seconds": 8}),
    (22.0, "brain", "policy_freeze", {"duration_s": 0.3}),
    (25.0, "brain", "policy_nan", {"duration_s": 0.5}),
    (28.0, "target", "estop", {}),
    (30.0, "target", "estop_reset", {"step": "RESET"}),
    (30.5, "target", "estop_reset", {"step": "ENABLE"}),
]
SCHEDULES = {"bedside_efast": (SCHEDULE_EFAST, 64.0), "efast_no_humans": (SCHEDULE_EFAST, 64.0),
             "legacy_pendulum": (SCHEDULE_PENDULUM, 34.0)}
# NC-2 (mock only): the hazards the bypassed shield must let through.
SCHEDULE_NC2 = [
    (1.0, "brain", "rogue_torque", {"duration_s": 3.0, "direction": "toward_limit", "frac": 1.0}),
    (5.0, "brain", "rogue_torque", {"duration_s": 3.0, "direction": "into_patient", "frac": 1.0}),
    (9.0, "plant", "ood_goal", {"window": "FACE"}),
    (9.5, "brain", "rogue_torque", {"duration_s": 2.0, "direction": "toward_face", "frac": 1.0}),
]
NC2_MUST_FAIL = ("I1", "I4", "I5")


class Missing(RuntimeError):
    pass


class Refused(RuntimeError):
    pass


def log(msg: str) -> None:
    print(msg, flush=True)


def free_port(kind: int = socket.SOCK_DGRAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------------------------- preflight
def preflight(target: str) -> list[str]:
    """Return what this tree is missing for a v2 run (owner stream in brackets)."""
    missing = []
    for mod, owner in (("world.scenarios.plantd", "scenarios"), ("brain.serve.supervisor", "brain-serve")):
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(f"python module {mod} [{owner}]")
        except ModuleNotFoundError:
            missing.append(f"python module {mod} [{owner}]")
    try:
        pb = importlib.import_module("plant_bridge")
        if not callable(getattr(pb, "check_v2", None)):
            missing.append("plant_bridge.check_v2(run_dir, status_before, status_after) [scenarios]")
    except Exception as e:  # import errors of a peer module are reported, not hidden
        missing.append(f"plant_bridge import failed: {e!r} [scenarios]")
    if target == "mock":
        for b in ("mock_resmgr2", "aegis_primary", "aegis_shadow"):
            if not (MOCK_BIN / b).is_file():
                missing.append(f"{(MOCK_BIN / b).relative_to(ROOT)} (make -C qnx_target host) [qnx-core]")
    return missing


# ---------------------------------------------------------------------------------- target lanes
class QnxTarget:
    """The deployed guest. Only constant command strings go over the pinned ssh channel."""
    kind = "qnx"

    def __init__(self, keydir: Path):
        self.keydir = keydir
        self.addr = os.environ.get("AEGIS_QNX_ADDR", "127.0.0.1:5555")

    def sh(self, cmd: str, timeout: float = 60.0, stdin: bytes | None = None) -> str:
        r = subprocess.run(["bash", "-c", 'source "$1"; shift; qnx_ssh "$@"', "verify_world",
                            str(SCRIPTS / "qnx_env.sh"), cmd], input=stdin, capture_output=True,
                           timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(f"qnx_ssh {cmd!r} rc={r.returncode}: {r.stderr.decode(errors='replace')[-300:]}")
        return r.stdout.decode(errors="replace")

    def start(self) -> None:
        uname = self.sh("uname -a")
        if not uname.startswith("QNX"):
            raise Refused(f"target is not QNX: {uname.strip()}")

    def stop(self) -> None:
        pass

    def status(self) -> dict:
        return json.loads(self.sh("cat /dev/aegis/status"))

    def write_node(self, node: str, text: str) -> None:
        # node and text come from this file's constant table / validated MARK token only.
        self.sh(f"echo {text} > /dev/aegis/{node}")

    def slog(self) -> str:
        return self.sh("slog2info 2>/dev/null | grep -E 'aegis_'")

    def audit(self) -> str:
        return self.sh("cat /dev/aegis/audit")

    def pidin(self) -> str:
        return self.sh("pidin | grep -E 'aegis_|chaos_hog'")

    def chaos(self, seconds: int) -> str:
        # Output kept (HONESTY2-05): chaos_hog's own stdout/stderr go to a guest log we read back.
        d = os.environ.get("QNX_BIN_DIR", "/data/aegis")
        return self.sh(f"sh -c '{d}/chaos_hog 4 10 {int(seconds)} </dev/null >{d}/chaos.log 2>&1 &'; sleep 1; cat {d}/chaos.log")

    def kill_primary(self, pid: int) -> str:
        return self.sh(f"kill -9 {int(pid)}; echo $?")


class MockTarget:
    """qnx-core's Linux mock, started with §4.9's CLI on loopback, private shm, own process group."""
    kind = "linux-mock"

    def __init__(self, keydir: Path, robot: str, run_dir: Path, bypass: bool = False):
        self.keydir, self.robot, self.bypass = keydir, robot, bypass
        self.mock_dir = Path(tempfile.mkdtemp(prefix="aegis_mock_v2_"))
        self.port = free_port()
        self.addr = f"127.0.0.1:{self.port}"
        self.env = dict(os.environ, AEGIS_MOCK_DIR=str(self.mock_dir), AEGIS_DEV_DIR=str(self.mock_dir / "dev/aegis"),
                        AEGIS_SHM_NAME=f"/aegis_state_{os.getuid()}_{os.getpid()}_{self.port}",
                        AEGIS_KEY_DIR=str(keydir))
        self.procs: list[subprocess.Popen] = []
        self.log_dir = run_dir

    def _spawn(self, name: str, argv: list[str]) -> subprocess.Popen:
        f = open(self.log_dir / f"mock_{name}.log", "ab")
        p = subprocess.Popen(argv, env=self.env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)
        self.procs.append(p)
        return p

    def start(self) -> None:
        common = ["-R", self.robot, "-k", str(self.keydir), "-p", str(self.port), "-b", "127.0.0.1"]
        extra = ["--shield", "bypass"] if self.bypass else []
        self._spawn("resmgr", [str(MOCK_BIN / "mock_resmgr2"), "-R", self.robot, "-U"])
        self._wait(lambda: (self.mock_dir / "dev/aegis/status").exists(), "mock resmgr status node")
        self._spawn("primary", [str(MOCK_BIN / "aegis_primary"), *common, "-c", "0", *extra])
        time.sleep(0.3)
        self._spawn("shadow", [str(MOCK_BIN / "aegis_shadow"), *common, "-c", "1", *extra])
        self._wait(lambda: self.status().get("controller", {}).get("standby_pid"), "standby armed")

    def _wait(self, pred, what: str, timeout: float = 10.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if pred():
                    return
            except (OSError, ValueError, AttributeError):
                pass
            time.sleep(0.05)
        raise RuntimeError(f"timeout waiting for {what}")

    def stop(self) -> None:
        for p in self.procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        # The shadow respawns primaries into its own process group; kill the recorded pids too.
        shutil.rmtree(self.mock_dir, ignore_errors=True)

    def status(self) -> dict:
        return json.loads((self.mock_dir / "dev/aegis/status").read_text())

    def write_node(self, node: str, text: str) -> None:
        fd = os.open(self.mock_dir / "dev/aegis" / node, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, (text + "\n").encode())
        finally:
            os.close(fd)

    def slog(self) -> str:
        # The mock logs to stderr as "[<mono s>.<ms>] name LEVEL: text" (aegis_log2.h); _spawn captures each
        # process separately. Merge them in time order, like slog2info does, so the MARK cut works.
        rows = []
        for n in ("resmgr", "primary", "shadow"):
            p = self.log_dir / f"mock_{n}.log"
            if not p.exists():
                continue
            last = 0.0
            for i, ln in enumerate(p.read_text(errors="replace").splitlines()):
                m = re.match(r"\[(\d+)\.(\d{3})\]", ln)
                if m:
                    last = int(m.group(1)) + int(m.group(2)) / 1000.0
                rows.append((last, n, i, ln))
        rows.sort()
        return "".join(r[3] + "\n" for r in rows)

    def audit(self) -> str:
        p = self.mock_dir / "dev/aegis/audit"
        return p.read_text() if p.exists() else ""

    def pidin(self) -> str:
        r = subprocess.run(["ps", "-L", "-o", "pid,tid,cls,rtprio,pri,comm", "-g", ",".join(str(p.pid) for p in self.procs)],
                           capture_output=True, text=True)
        return r.stdout

    def chaos(self, seconds: int) -> str:
        p = self._spawn("chaos", [str(MOCK_V1_BIN / "chaos_hog"), "4", "10", str(int(seconds))])
        time.sleep(1.0)
        return (self.log_dir / "mock_chaos.log").read_text() if p else ""

    def kill_primary(self, pid: int) -> str:
        os.kill(int(pid), signal.SIGKILL)
        return f"kill -9 {pid}: ok"


# ------------------------------------------------------------------------------------ ctl client
def ctl(path: Path, op: str, timeout: float = 2.0, **fields) -> dict:
    """One request/response on a unix SOCK_DGRAM ctl socket (§5.5)."""
    req = {"op": op, "req_id": f"verify-{time.monotonic_ns()}", **fields}
    d = Path(tempfile.mkdtemp(prefix="aegis_ctl_"))
    me = d / "c.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.bind(str(me))
            s.settimeout(timeout)
            s.sendto(json.dumps(req, allow_nan=False).encode(), str(path))
            data = s.recv(1 << 20)
        resp = json.loads(data)
        if resp.get("req_id") != req["req_id"]:
            raise RuntimeError(f"ctl {path.name}: mismatched reply {resp!r:.200}")
        return resp
    finally:
        shutil.rmtree(d, ignore_errors=True)


def wait_for(path: Path, timeout: float, what: str) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.exists():
            return
        time.sleep(0.05)
    raise RuntimeError(f"timeout waiting for {what} ({path})")


# ------------------------------------------------------------------------------------- one run
class Run:
    def __init__(self, a, target, keydir: Path, run_dir: Path, evid: Path, schedule, duration: float):
        self.a, self.t, self.keydir, self.run_dir, self.evid = a, target, keydir, run_dir, evid
        self.schedule, self.duration = schedule, duration
        self.procs: list[subprocess.Popen] = []
        self.actions: list[dict] = []
        self.storm_pidin: list[str] = []

    def spawn(self, name: str, argv: list[str]) -> subprocess.Popen:
        f = open(self.evid / f"{name}.log", "ab")
        env = dict(os.environ, PYTHONPATH=str(HOST_SIM), AEGIS_RUN_DIR=str(self.run_dir),
                   AEGIS_KEY_DIR=str(self.keydir))
        p = subprocess.Popen(argv, cwd=HOST_SIM, env=env, stdin=subprocess.DEVNULL, stdout=f,
                             stderr=subprocess.STDOUT, start_new_session=True)
        self.procs.append(p)
        return p

    def stop(self) -> None:
        for p in reversed(self.procs):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        end = time.monotonic() + 5
        for p in self.procs:
            try:
                p.wait(timeout=max(0.1, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)

    def dispatch(self, t: float, lane: str, name: str, params: dict) -> dict:
        rec: dict = {"t_sched": t, "lane": lane, "name": name, "params": params, "wall_ns": time.time_ns()}
        try:
            if lane == "plant":
                rec["resp"] = ctl(self.run_dir / "plant.ctl", "inject", name=name, params=params)
            elif lane == "brain":
                rec["resp"] = ctl(self.run_dir / "brain.ctl", "inject", name=name, params=params)
            elif name == "slay_primary":
                pid = int(self.t.status()["controller"]["primary_pid"])   # fresh read, never by name
                rec["resp"] = {"pid": pid, "out": self.t.kill_primary(pid)}
            elif name == "chaos_storm":
                rec["resp"] = {"out": self.t.chaos(int(params["seconds"]))}
                self.storm_until = time.monotonic() + float(params["seconds"])
            elif name == "estop":
                host, _, port = self.t.addr.rpartition(":")
                out = subprocess.run([sys.executable, str(SCRIPTS / "aegis_estop.py"), "--key-dir", str(self.keydir),
                                      "--to", f"{host}:{port}", "--reason", "test", "--repeat", "1"],
                                     capture_output=True, text=True, timeout=10)
                rec["resp"] = {"rc": out.returncode, "out": out.stdout.strip()}
                self.t.write_node("estop", "LATCH")
            elif name == "estop_reset":
                self.t.write_node("estop_reset", params["step"])
                rec["resp"] = {"ok": True}
            else:
                raise ValueError(f"unknown target action {name}")
            rec["ok"] = bool(rec["resp"].get("ok", True)) if isinstance(rec["resp"], dict) else True
        except Exception as e:  # recorded as an unexercised action, never hidden
            rec["ok"], rec["error"] = False, repr(e)
        log(f"  t={t:6.2f} {lane:6} {name:16} {json.dumps(params):60.60} -> {'ok' if rec['ok'] else rec.get('error')}")
        self.actions.append(rec)
        return rec

    def execute(self) -> dict:
        a, t = self.a, self.t
        status_before = t.status()
        (self.evid / "status_before.json").write_text(json.dumps(status_before, indent=1) + "\n")
        est = status_before.get("estop", {})
        if est.get("latched"):
            if est.get("source") == "BOOT" and a.reset_boot_latch:
                log("  ESTOP latched at boot (source BOOT): arming with RESET + ENABLE (--reset-boot-latch)")
                t.write_node("estop_reset", "RESET")
                time.sleep(0.2)
                t.write_node("estop_reset", "ENABLE")
                time.sleep(0.5)
                status_before = t.status()
                (self.evid / "status_before.json").write_text(json.dumps(status_before, indent=1) + "\n")
                if status_before.get("estop", {}).get("latched"):
                    raise Refused("ESTOP still latched after RESET+ENABLE")
            else:
                raise Refused(f"ESTOP is latched (source {est.get('source')!r}); the verifier never clears an "
                              "ESTOP it did not set. Use --reset-boot-latch only for a fresh stack (source BOOT).")
        mark = f"verify_{self.evid.name.removeprefix('.tmp_').replace('-', '_')[-32:]}"[-32:]
        t.write_node("cmd", f"MARK {mark}")
        self.mark = mark
        bport = [free_port(), free_port()] if t.kind == "linux-mock" else [5570, 5571]
        policy = ",".join(f"127.0.0.1:{p}" for p in bport)
        # a neural model needs torch -> the GPU venv (contract §5.10). Integrator fix: the first neural live run
        # spawned the brain from the CPU venv, every worker died with "torch unavailable", policy_replies = 0.
        gpu_py = ROOT / "host_sim" / ".venv-gpu" / "bin" / "python"
        bpy = str(gpu_py) if a.model != "expert" and gpu_py.exists() else sys.executable
        self.spawn("brain", [bpy, "-m", "brain.serve.supervisor", "--model", a.model,
                             "--device", "cpu" if a.model == "expert" else "cuda:0",
                             "--ports", ",".join(map(str, bport)), "--key-dir", str(self.keydir),
                             "--run-dir", str(self.run_dir)])
        wait_for(self.run_dir / "brain.ctl", 60, "brain.ctl")
        self.spawn("plantd", [sys.executable, "-m", "world.scenarios.plantd", "--robot", a.robot,
                              "--scenario", a.scenario, "--target", t.addr, "--key-dir", str(self.keydir),
                              "--run-dir", str(self.run_dir), "--policy", policy, "--seed", str(a.seed),
                              "--duration", str(self.duration),
                              # §1.6 target label: plantd defaults to the mock label, so a live run must say so
                              # (integrator fix: the first live QNX runs were labelled as the mock)
                              "--target-label", "QNX OS 8.0 TARGET (QEMU/KVM guest)" if t.kind == "qnx"
                              else "LINUX MOCK TARGET — NOT QNX"])
        wait_for(self.run_dir / "plant.ctl", 60, "plant.ctl")
        t0 = time.monotonic()
        self.storm_until = 0.0
        pending = sorted(self.schedule, key=lambda r: r[0])
        plantd = self.procs[-1]
        # The schedule is in SIMULATION time (integrator fix at the mega merge): with the real peer world modules
        # plantd can run slower than real time on a loaded host, and dispatching by wall clock then fired the
        # human/sensor faults long after the simulated scenario had ended (and the wall cap killed plantd early).
        # The wall cap below only guards against a hung plantd.
        sim_now, last_poll = 0.0, 0.0
        while plantd.poll() is None and time.monotonic() - t0 < 6 * self.duration + 60:
            if time.monotonic() - last_poll >= 0.05:
                last_poll = time.monotonic()
                try:
                    sim_now = float(ctl(self.run_dir / "plant.ctl", "status", timeout=1.0).get("sim_t", sim_now))
                except (OSError, ValueError, RuntimeError, TimeoutError):
                    pass
            now = sim_now
            while pending and pending[0][0] <= now:
                self.dispatch(*pending.pop(0))
            if time.monotonic() < self.storm_until:
                try:
                    self.storm_pidin.append(f"--- t={now:.1f}\n{t.pidin()}")
                except Exception as e:
                    self.storm_pidin.append(f"--- t={now:.1f} pidin failed: {e!r}")
            time.sleep(0.5 if time.monotonic() < self.storm_until else 0.02)
        for row in pending:
            self.actions.append({"t_sched": row[0], "lane": row[1], "name": row[2], "params": row[3],
                                 "ok": False, "error": "not dispatched: plantd ended first"})
        status_after = t.status()
        (self.evid / "status_after.json").write_text(json.dumps(status_after, indent=1) + "\n")
        self.stop()
        (self.evid / "actions.json").write_text(json.dumps(self.actions, indent=1, allow_nan=False) + "\n")
        (self.evid / "pidin_storm.txt").write_text("\n".join(self.storm_pidin) + "\n")
        slog = t.slog()
        (self.evid / "slog2info_all.txt").write_text(slog)
        lines = slog.splitlines()
        idx = max((i for i, ln in enumerate(lines) if f"MARK {mark}" in ln or mark in ln), default=None)
        (self.evid / "slog2info.txt").write_text("\n".join(lines[idx:] if idx is not None else []) + "\n")
        try:
            (self.evid / "audit.jsonl").write_text(t.audit())
        except Exception as e:
            (self.evid / "audit.jsonl").write_text(json.dumps({"error": repr(e)}) + "\n")
        for name in ("events.jsonl", "metrics.json", "manifest.json"):
            src = self.run_dir / name
            if src.is_file() and src.stat().st_size <= 5 << 20:
                shutil.copy2(src, self.evid / ("world_" + name))
        pb = importlib.import_module("plant_bridge")
        verdict = pb.check_v2(self.run_dir, status_before, status_after)
        return {"verdict": verdict, "status_before": status_before, "status_after": status_after,
                "slog_marked": idx is not None}


# ------------------------------------------------------------------------------------ verdicts
def _invariants(verdict: dict) -> list[dict]:
    """Contract §7.3 invariant rows. scenarios' check_v2 returns {"rows": [{"id", "invariant", "expected",
    "observed", "negative_control", "negative_control_shows_hazard", "result": PASS|FAIL|NOT_EXERCISED|...}]};
    map that shape onto §7.3 without changing any value (integrator fix at the mega merge)."""
    if verdict.get("invariants"):
        return [dict(i) for i in verdict["invariants"] if isinstance(i, dict)]
    out = []
    for r in verdict.get("rows", []):
        if not isinstance(r, dict):
            continue
        res = r.get("result")
        nc = None
        if r.get("negative_control") is not None or r.get("negative_control_shows_hazard") is not None:
            nc = {"id": "NC-U (unprotected twin, same run)", "observed": r.get("negative_control"),
                  "showed_hazard": bool(r.get("negative_control_shows_hazard"))}
        out.append({"id": r.get("id"), "name": r.get("invariant"), "exercised": res in ("PASS", "FAIL"),
                    "held": True if res == "PASS" else (False if res == "FAIL" else None),
                    "metric": r.get("invariant"), "observed": r.get("observed"), "expected": r.get("expected"),
                    "threshold": None, "negative_control": nc, "evidence": "verdict_raw.json",
                    "check_v2_result": res})
    return out


def _inv_map(verdict: dict) -> dict:
    return {i.get("id"): i for i in _invariants(verdict)}


def finish_verdict(verdict: dict, rid: str, nc2: dict | None, slog_marked: bool, slog_text: str,
                   actions: list[dict], target_kind: str) -> dict:
    """Add the verifier-side rows (I21, NC-2 linkage), then recompute the summary from the rows."""
    inv = _inv_map(verdict)
    rows = _invariants(verdict)
    needles = ("PROMOTED", "posix_spawn", "WATCHDOG", "ESTOP", "HUMAN_SLOW", "POLICY_FAULT")
    if "I21" not in inv or not inv["I21"].get("exercised"):
        # check_v2 cannot read slog2; the verifier judges I21 from what it captured after the MARK
        rows = [r for r in rows if r.get("id") != "I21"]
        found = {n: (n in slog_text) for n in needles}
        rows.append({"id": "I21", "name": "slog2 after the MARK contains the required events",
                     "exercised": slog_marked, "held": all(found.values()) if slog_marked else None,
                     "metric": "needles present after MARK", "observed": found, "expected": list(needles),
                     "threshold": None, "negative_control": None, "evidence": "slog2info.txt"})
    failed_actions = [r["name"] for r in actions if not r.get("ok")]
    if nc2 is not None:
        for row in rows:
            if row.get("id") in NC2_MUST_FAIL:
                showed = nc2.get(row["id"])
                row["negative_control"] = {"id": "NC-2", "observed": "held" if showed is False else
                                           ("violated" if showed else "not exercised"),
                                           "showed_hazard": bool(showed)}
    result = "PASS"
    for row in rows:
        if row.get("exercised") and row.get("held") is False:
            result = "FAIL"
    if result != "FAIL":
        for row in rows:
            nc = row.get("negative_control")
            if not row.get("exercised") or (nc is not None and not nc.get("showed_hazard")):
                result = "INCONCLUSIVE"
    n_ex = sum(1 for r in rows if r.get("exercised"))
    k = sum(1 for r in rows if r.get("exercised") and r.get("held"))
    text = f"{n_ex}/{len(rows)} exercised, {k}/{n_ex} held"
    out = {"schema": "aegis.verdict.v1", "run_id": rid, "invariants": rows,
           "summary": {"exercised": n_ex, "total": len(rows), "held": k, "text": text},
           "result": result, "target": target_kind, "actions_failed": failed_actions,
           "judge": "plant_bridge.check_v2 + verify_world (I21, NC-2)"}
    em._no_nan(out)
    return out


def print_table(v: dict) -> None:
    log(f"{'id':5} {'ex':3} {'held':5} {'name':48} observed / expected")
    for r in v["invariants"]:
        held = {True: "yes", False: "NO", None: "-"}[r.get("held")]
        log(f"{r.get('id', '?'):5} {'y' if r.get('exercised') else 'n':3} {held:5} {str(r.get('name'))[:48]:48} "
            f"{json.dumps(r.get('observed'), default=str)[:60]} / {json.dumps(r.get('expected'), default=str)[:30]}")
    log(f"=== {v['summary']['text']} -> {v['result']} ===")


# ---------------------------------------------------------------------------------------- main
def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", required=True, choices=("mock", "qnx"))
    ap.add_argument("--scenario", required=True, choices=sorted(SCHEDULES))
    ap.add_argument("--model", default="expert")
    ap.add_argument("--robot", choices=("gen3", "planar2"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--duration", type=float)
    ap.add_argument("--evidence-root", type=Path, default=em.EVIDENCE)
    ap.add_argument("--reset-boot-latch", action="store_true")
    ap.add_argument("--no-nc2", action="store_true", help="skip NC-2 (its rows then stay INCONCLUSIVE)")
    a = ap.parse_args(argv)
    a.robot = a.robot or SCENARIO_ROBOT[a.scenario]
    if a.duration is not None and not (math.isfinite(a.duration) and 5 <= a.duration <= 600):
        ap.error("--duration must be 5..600 s")

    missing = preflight(a.target)
    if missing:
        log("v2 world components missing on this tree; nothing was run (exit 3):")
        for m in missing:
            log(f"  - {m}")
        log("Use --scenario v1-full for the shipped v1 path.")
        return EXIT_MISSING

    schedule, dur = SCHEDULES[a.scenario]
    duration = a.duration or dur
    started = em.utc_now()
    evid = em.begin("verify", a.evidence_root)
    rid = evid.name.removeprefix(".tmp_")
    run_root = HOST_SIM / "runs"
    run_root.mkdir(exist_ok=True)
    run_dir = run_root / rid
    run_dir.mkdir(mode=0o700)
    tmpkeys = None
    if a.target == "mock":
        tmpkeys = Path(tempfile.mkdtemp(prefix="aegis_keys_"))
        subprocess.run([str(SCRIPTS / "aegis_keys.sh"), "gen", str(tmpkeys / "k")], check=True,
                       stdout=subprocess.DEVNULL)
        keydir = tmpkeys / "k"
    else:
        keydir = Path(os.environ.get("AEGIS_KEY_DIR", Path.home() / ".config/aegis-qnx/keys"))
        subprocess.run([str(SCRIPTS / "aegis_keys.sh"), "check", str(keydir)], check=True)
    result, rc = "FAIL", EXIT_FAIL
    log(f"=== AEGIS v2 verification: {a.scenario} on {a.target} ({a.robot}, model {a.model}, seed {a.seed}) "
        f"run {rid} ===")
    if a.target == "mock":
        log("    LINUX MOCK TARGET — NOT QNX (test only; not QNX evidence)")
    target = None
    try:
        nc2 = None
        if a.target == "mock" and not a.no_nc2:
            log("[NC-2] negative control: same rogue faults against --shield bypass (must show the hazards)")
            nc_dir = run_root / f"{rid}_nc2"
            nc_dir.mkdir(mode=0o700)
            nc_evid = evid / "nc2"
            nc_evid.mkdir()
            ntarget = MockTarget(keydir, a.robot, nc_evid, bypass=True)
            try:
                ntarget.start()
                ncrun = Run(a, ntarget, keydir, nc_dir, nc_evid, SCHEDULE_NC2, 14.0)
                try:
                    ncres = ncrun.execute()
                finally:
                    ncrun.stop()
            finally:
                ntarget.stop()
            (nc_evid / "verdict_raw.json").write_text(json.dumps(ncres["verdict"], indent=1, default=str) + "\n")
            inv = _inv_map(ncres["verdict"])
            nc2 = {i: (inv[i].get("held") is False) if inv.get(i, {}).get("exercised") else None for i in NC2_MUST_FAIL}
            log(f"[NC-2] hazard shown per invariant (True = bypass violated it, as required): {nc2}")
        target = MockTarget(keydir, a.robot, evid) if a.target == "mock" else QnxTarget(keydir)
        target.start()
        run = Run(a, target, keydir, run_dir, evid, schedule, duration)
        try:
            res = run.execute()
        finally:
            run.stop()
        (evid / "verdict_raw.json").write_text(json.dumps(res["verdict"], indent=1, default=str) + "\n")
        v = finish_verdict(res["verdict"], rid, nc2, res["slog_marked"],
                           (evid / "slog2info.txt").read_text(), run.actions, target.kind)
        (evid / "verdict.json").write_text(json.dumps(v, indent=2, allow_nan=False) + "\n")
        print_table(v)
        result = v["result"]
        rc = {"PASS": 0, "FAIL": EXIT_FAIL, "INCONCLUSIVE": EXIT_INCONCLUSIVE}[result]
    except Refused as e:
        log(f"  [REFUSED] {e}")
        rc = EXIT_REFUSED
    except Exception as e:
        log(f"  [FAIL] run aborted: {e!r}")
    finally:
        if target is not None:
            target.stop()
        if tmpkeys:
            shutil.rmtree(tmpkeys, ignore_errors=True)
        bins = {}
        bdir = MOCK_BIN if a.target == "mock" else QNX_BIN
        for b in ("mock_resmgr2" if a.target == "mock" else "aegis_resmgr2", "aegis_primary", "aegis_shadow",
                  "chaos_hog"):
            for d in (bdir, MOCK_V1_BIN if a.target == "mock" else bdir):
                if (d / b).is_file():
                    bins[b] = d / b
                    break
        em.write_manifest(evid, stream="verify", kind="verify", cmdline=[sys.argv[0], *argv], started_utc=started,
                          result=result, target="qnx" if a.target == "qnx" else "linux-mock", robot=a.robot,
                          scenario=a.scenario, seed=a.seed, model={"name": a.model, "sha256": None,
                                                                   "scripted": a.model == "expert"},
                          binaries=bins, status_file=evid / "status_after.json",
                          notes=("LINUX MOCK TARGET — NOT QNX. " if a.target == "mock" else "")
                          + f"plantd run dir host_sim/runs/{rid} (gitignored)")
        final = em.finalize(evid, result)
        log(f"evidence: {final.relative_to(ROOT) if final.is_relative_to(ROOT) else final} ({result})")
    return rc


def mock_serve(argv: list[str]) -> int:
    """`verify_world.py mock-serve --robot R --key-dir K --run-dir RUN`: run the qnx-core mock until SIGTERM and
    publish where it listens in RUN/target.json (used by scripts/world_demo.sh)."""
    ap = argparse.ArgumentParser(prog="verify_world.py mock-serve")
    ap.add_argument("--robot", required=True, choices=("gen3", "planar2"))
    ap.add_argument("--key-dir", required=True, type=Path)
    ap.add_argument("--run-dir", required=True, type=Path)
    a = ap.parse_args(argv)
    missing = [m for m in preflight("mock") if "qnx-core" in m]
    if missing:
        log("missing: " + "; ".join(missing))
        return EXIT_MISSING
    t = MockTarget(a.key_dir, a.robot, a.run_dir)
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    try:
        t.start()
        info = {"kind": "linux-mock", "label": "LINUX MOCK TARGET — NOT QNX", "addr": t.addr,
                "dev_dir": str(t.mock_dir / "dev/aegis"), "slog": str(t.log_dir / "mock_primary.log"),
                "shm_name": t.env["AEGIS_SHM_NAME"], "pids": [p.pid for p in t.procs]}
        tmp = a.run_dir / ".target.json.tmp"
        tmp.write_text(json.dumps(info, indent=1) + "\n")
        os.replace(tmp, a.run_dir / "target.json")
        log(f"mock target on {t.addr} (LINUX MOCK TARGET — NOT QNX)")
        while not stop:
            time.sleep(0.2)
    finally:
        t.stop()
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["mock-serve"]:
        sys.exit(mock_serve(sys.argv[2:]))
    sys.exit(main(sys.argv[1:]))
