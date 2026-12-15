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

# ---------------------------------------------------------------------------------------------------------------
ROBOT_DOUBLE = r'''
# TEST DOUBLE (contract §10.3) of world.robot (owned by the robot stream), used ONLY by
# tests/test_brain_serve_*.py, injected into brain-serve worker subprocesses via PYTHONPATH.  It implements the
# §5.1 API surface brain-serve uses (load_robot, RobotSpec.n/.params, Kin.mass/bias/gravity/fk_tool/jac_tool/
# world_to_base) for a textbook planar 2-link arm with point masses.  Never imported outside these tests; once the
# real world.robot is on the path (host_sim/ comes first in PYTHONPATH) the real one wins.
import numpy as np

L1, L2, M1, M2, G = 0.5, 0.5, 1.0, 1.0, 9.81
PARAMS = {"robot": "planar2", "robot_id": 1, "n": 2, "q_min": [-2.2, -2.0], "q_max": [2.2, 2.0],
          "tau_max": [18.0, 14.0], "dq_max": [3.5, 3.5]}


class RobotSpec:
    def __init__(self, name):
        if name != "planar2":
            raise ValueError(f"test double only knows planar2, not {name!r}")
        self.name, self.n, self.params = name, 2, dict(PARAMS)


def load_robot(name):
    return RobotSpec(name)


class Kin:
    def __init__(self, spec, payload_kg=0.0):
        self.spec = spec

    def mass(self, q):
        c2 = np.cos(q[1])
        m11 = M1 * L1**2 + M2 * (L1**2 + 2 * L1 * L2 * c2 + L2**2)
        m12 = M2 * (L1 * L2 * c2 + L2**2)
        return np.array([[m11, m12], [m12, M2 * L2**2]])

    def gravity(self, q):
        # angles from the downward vertical; x horizontal, z up
        g1 = (M1 + M2) * G * L1 * np.sin(q[0]) + M2 * G * L2 * np.sin(q[0] + q[1])
        return np.array([g1, M2 * G * L2 * np.sin(q[0] + q[1])])

    def bias(self, q, dq):
        h = -M2 * L1 * L2 * np.sin(q[1])
        c = np.array([h * (2 * dq[0] * dq[1] + dq[1] ** 2), -h * dq[0] ** 2])
        return c + self.gravity(q)

    def fk_tool(self, q):
        x = L1 * np.sin(q[0]) + L2 * np.sin(q[0] + q[1])
        z = -L1 * np.cos(q[0]) - L2 * np.cos(q[0] + q[1])
        a = q[0] + q[1]   # tool +Z along the second link, pointing away from the elbow
        # rotation about +Y by angle (pi - a) maps tool +Z to (sin a, 0, -cos a)
        th = np.pi - a
        return np.array([x, 0.0, z]), np.array([np.cos(th / 2), 0.0, np.sin(th / 2), 0.0])

    def jac_tool(self, q):
        j = np.zeros((6, 2))
        j[0] = [L1 * np.cos(q[0]) + L2 * np.cos(q[0] + q[1]), L2 * np.cos(q[0] + q[1])]
        j[2] = [L1 * np.sin(q[0]) + L2 * np.sin(q[0] + q[1]), L2 * np.sin(q[0] + q[1])]
        j[4] = [1.0, 1.0]
        return j

    def world_to_base(self, p):
        return np.asarray(p, dtype=float)

    def base_to_world(self, p):
        return np.asarray(p, dtype=float)
'''

# TEST DOUBLE (contract §10.3) of brain.train.arch (owned by brain-train): an MLP builder for "mlp:<d0>-<d1>-...".
ARCH_DOUBLE = r'''
import torch.nn as nn


def build(arch):
    kind, _, dims = arch.partition(":")
    if kind != "mlp":
        raise ValueError(arch)
    d = [int(x) for x in dims.split("-")]
    layers = []
    for i in range(len(d) - 1):
        layers.append(nn.Linear(d[i], d[i + 1]))
        if i < len(d) - 2:
            layers.append(nn.Tanh())
    return nn.Sequential(*layers)
'''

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
    pp = root / "pp"
    (pp / "world" / "robot").mkdir(parents=True, exist_ok=True)
    (pp / "world" / "robot" / "__init__.py").write_text(ROBOT_DOUBLE)
    if neural:
        (pp / "brain" / "train").mkdir(parents=True, exist_ok=True)
        (pp / "brain" / "train" / "arch.py").write_text(ARCH_DOUBLE)
    return pp


def make_neural_model(root: Path, hidden=256, seed=0) -> Path:
    """A randomly initialised MLP in a registry (NOT a trained policy; labelled in the registry entry)."""
    import hashlib
    import torch
    sys.path.insert(0, str(root / "pp"))
    try:
        from brain.train.arch import build  # the double written by write_doubles(neural=True)
    finally:
        sys.path.pop(0)
    md = root / "models"
    md.mkdir(exist_ok=True)
    arch = f"mlp:{OBS_DIM}-{hidden}-{hidden}-{N}"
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
