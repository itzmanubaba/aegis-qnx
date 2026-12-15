"""Shared rig for brain-serve process tests (imported only by tests/test_brain_serve_*.py).

Lives in a test_brain_serve* file because brain-serve owns only those test paths; it holds no tests itself.
"""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

HOST_SIM = Path(__file__).resolve().parents[1]

# Integrator (merge of mega/robot + mega/brain-train): the world.robot and brain.train.arch TEST DOUBLES that used to
# be written here are gone; the real modules are in host_sim/ and are what the worker subprocesses import.

KEY_NAMES = ["plant", "policy", "cmd", "estop", "obs", "policy_u"]
KEY_FILES = {"plant": "plant.key", "policy": "policy.key", "cmd": "cmd.key", "estop": "estop.key",
             "obs": "obs.key", "policy_u": "policy_u.key"}
N, OBS_DIM = 2, 4 * 2 + 12


def make_keyring(d: Path) -> dict:
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    keys = {}
    for n in KEY_NAMES:
        k = os.urandom(32)
        p = d / KEY_FILES[n]
        p.write_bytes(k)
        p.chmod(0o600)
        keys[n] = k
    return keys


def write_doubles(root: Path, neural: bool = False) -> Path:
    """Kept for callers' signatures: returns an empty extra-PYTHONPATH dir (no doubles are injected any more)."""
    pp = root / "pp"
    pp.mkdir(parents=True, exist_ok=True)
    return pp


def make_neural_model(root: Path, hidden=256, seed=0) -> Path:
    """A randomly initialised MLP in a registry (NOT a trained policy; labelled in the registry entry)."""
    import hashlib
    import torch
    from brain.train.arch import build  # the real brain-train module
    md = root / "models"
    md.mkdir(exist_ok=True)
    arch = f"mlp:{OBS_DIM}-{hidden}-{hidden}-{N}:tanh"
    torch.manual_seed(seed)
    net = build(arch)
    f = md / "test_rand_mlp.pt"
    torch.save(net.state_dict(), f)
    sha = hashlib.sha256(f.read_bytes()).hexdigest()
    reg = {"schema": "aegis.models.v1", "models": [{
        "name": "test_rand_mlp", "file": f.name, "sha256": sha, "arch": arch, "obs_dim": OBS_DIM, "n": N,
        "robot": "planar2", "act_scale": [9.0, 7.0], "obs_mean": [0.0] * OBS_DIM, "obs_std": [1.0] * OBS_DIM,
        "card": "random init, test only (not trained)", "eval": None, "trained_run": None}]}
    (md / "registry.json").write_text(json.dumps(reg))
    return md


def obs_vec(t: float, rng=None) -> list:
    q = [0.4 * np.sin(t), 0.3 * np.cos(t)]
    dq = [0.4 * np.cos(t), -0.3 * np.sin(t)]
    o = q + dq + [q[0] + 0.05, q[1] - 0.05] + dq + [0.0] * 6 + [0.0, 0.0] + [1.0, 0.0, 0.0, 0.0]
    assert len(o) == OBS_DIM
    return o


class Rig:
    def __init__(self, root: Path, model="expert", device="cpu", standby="on", neural=False, models_dir=None,
                 extra_args=()):
        sys.path.insert(0, str(HOST_SIM))
        self.root = root
        self.keys = make_keyring(root / "keys")
        self.pp = write_doubles(root, neural=neural)
        self.run = root / "run"
        self.model, self.device = model, device
        self.models_dir = models_dir
        self.args = [sys.executable, "-m", "brain.serve.supervisor", "--model", model, "--device", device,
                     "--ports", "0,0", "--key-dir", str(root / "keys"), "--run-dir", str(self.run),
                     "--standby", standby, "--robot", "planar2", "--cpus", ""] + list(extra_args)
        if models_dir:
            self.args += ["--models-dir", str(models_dir)]
        self.proc = None
        self.log = None

    def start(self, timeout=60.0, n_ready=2):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.pp)
        self.log = open(self.root / "supervisor.log", "wb")
        self.proc = subprocess.Popen(self.args, cwd=str(HOST_SIM), env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        return self.wait_ready(n_ready, timeout)

    def wait_ready(self, n_ready=2, timeout=60.0):
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            assert self.proc.poll() is None, self.tail()
            p = self.run / "brain_ports.json"
            if p.exists():
                try:
                    d = json.loads(p.read_text())
                except json.JSONDecodeError:
                    d = {"ports": []}
                if len(d["ports"]) >= n_ready:
                    return d
            time.sleep(0.05)
        raise AssertionError("brain workers not ready\n" + self.tail())

    def tail(self):
        out = []
        for f in sorted(self.root.glob("supervisor.log")) + sorted(self.run.glob("brain_worker_*.log")):
            out.append(f"--- {f.name}\n" + f.read_text(errors="replace")[-3000:])
        return "\n".join(out)

    def ctl(self, op, **kw):
        from brain.serve.client import ctl_request
        return ctl_request(str(self.run / "brain.ctl"), {"op": op, **kw}, timeout=10.0)

    def stats(self):
        return self.ctl("stats")

    def ports(self):
        return self.stats()["ports"]

    def client(self, plant_session=0x5EED5EED5EED5EED):
        from brain.serve.client import BrainClient
        return BrainClient(self.ports(), {"obs": self.keys["obs"], "policy_u": self.keys["policy_u"]},
                           plant_session, n_joints=N, robot_id=1)

    def events(self):
        p = self.run / "brain_events.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def stop(self):
        if self.proc is None:
            return
        if self.proc.poll() is None:
            try:
                self.ctl("stop")
                self.proc.wait(timeout=10)
            except Exception:
                pass
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        try:  # any worker left in the session (should be none: PR_SET_PDEATHSIG)
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.log.close()


def drive(client, seconds, rate_hz=100.0, twins=("P", "U"), seq0=1, t0=None, on_tick=None):
    """Send OBS for each twin at rate_hz for `seconds`; returns (records, last_seq, per-tick log)."""
    recs, ticks = [], []
    seq = seq0
    period = 1.0 / rate_hz
    t_start = time.monotonic() if t0 is None else t0
    nxt = time.monotonic()
    while time.monotonic() - t_start < seconds:
        t = time.monotonic() - t_start
        for tw in twins:
            client.send_obs(tw, obs_vec(t), seq, int(t * 1e9), plant_step=seq)
        got = client.poll()
        recs.extend(got)
        ticks.append((time.monotonic(), seq, len(got)))
        if on_tick:
            on_tick(seq)
        seq += 1
        nxt += period
        time.sleep(max(0.0, nxt - time.monotonic()))
    time.sleep(0.05)
    recs.extend(client.poll())
    return recs, seq, ticks
