"""Policy models served by brain-serve workers (contract §5.8, §5.9, §5.14).

* `expert`          SCRIPTED REFERENCE POLICY: joint-space computed torque on `world.robot.Kin`
                    (tau = bias(q,dq) + M(q)(Kp e + Kd de), clipped to ±tau_max).  Gains are design values.
* `<registry name>` NEURAL POLICY from `models/registry.json`: architecture from `brain.train.arch.build`,
                    weights loaded with `weights_only=True` after a sha256 check against the registry;
                    tau = Kin.gravity(q) + act_scale ⊙ tanh(net((obs − mean)/std)).  On CUDA the forward pass is
                    captured in CUDA graphs (batch 1 and 2); cudnn.benchmark off; fp32 eager otherwise; never
                    torch.compile / bf16 (sm_60).
* `moonshot:<name>` plugin, see `plugins.py`.

Every missing dependency raises ModelError with the reason; nothing falls back silently.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np

from . import wire

REPO = Path(__file__).resolve().parents[3]
DEFAULT_MODELS_DIR = REPO / "models"
EXPERT_KP = 100.0   # design value (rad/s^2 per rad): critically damped with KD at omega = 10 rad/s
EXPERT_KD = 20.0    # design value
OOD_THRESHOLD = 3.0  # design value: RMS of the normalised observation above which rflags.OOD is set


class ModelError(RuntimeError):
    pass


def file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class RobotInfo:
    """Robot limits and kinematics from `world.robot` (robot stream).  Fails loudly if unavailable."""

    def __init__(self, robot: str):
        try:
            from world.robot import Kin, load_robot  # noqa: PLC0415  (robot stream, contract §5.1)
        except Exception as e:  # ImportError or anything the package raises at import
            raise ModelError(f"world.robot unavailable ({type(e).__name__}: {e}); "
                             f"brain-serve needs the robot model to serve robot {robot!r}") from e
        self.name = robot
        self.spec = load_robot(robot)
        self.kin = Kin(self.spec, payload_kg=0.0)
        p = self.spec.params
        self.n = int(self.spec.n)
        self.robot_id = int(p.get("robot_id", wire.ROBOT_IDS.get(robot, 0)))
        self.q_min = np.asarray(p["q_min"], dtype=np.float64)
        self.q_max = np.asarray(p["q_max"], dtype=np.float64)
        self.tau_max = np.asarray(p["tau_max"], dtype=np.float64)
        self.obs_dim = 4 * self.n + 12


class Model:
    name = "?"
    scripted = False
    sha256: str | None = None
    arch = None
    device = "cpu"
    differentiable = False
    has_weights = False

    def __init__(self, robot: RobotInfo):
        self.robot = robot
        self.n = robot.n
        self.obs_dim = robot.obs_dim

    @property
    def model_hash32(self) -> int:
        return wire.model_hash32(self.sha256) if self.sha256 else 0

    def label(self) -> str:
        if self.scripted:
            return "SCRIPTED REFERENCE POLICY (hand-written)"
        return f"NEURAL POLICY ({self.arch}, sha256:{(self.sha256 or '')[:12]}) on {self.device}"

    def act(self, obs: np.ndarray) -> np.ndarray:          # (B, obs_dim) -> (B, n)
        raise NotImplementedError

    def ood(self, obs: np.ndarray) -> np.ndarray:          # (B,)
        return np.zeros(obs.shape[0])

    def warmup(self, k: int = 50) -> None:
        x = self.golden_obs()
        for _ in range(k):
            self.act(x)

    def golden_obs(self) -> np.ndarray:
        """A fixed, in-range observation: q = q_ref = mid-range of the software limits, zero velocity."""
        n = self.n
        mid = 0.5 * (self.robot.q_min + self.robot.q_max)
        o = np.zeros((1, self.obs_dim), dtype=np.float32)
        o[0, 0:n] = mid
        o[0, 2 * n:3 * n] = mid
        o[0, 4 * n + 8] = 1.0  # window RUQ one-hot
        return o

    def self_test(self) -> dict:
        """Golden-input self test (AI3-01): two runs on the same input must be finite and identical within 1e-4."""
        x = self.golden_obs()
        a = np.array(self.act(x), dtype=np.float64)
        b = np.array(self.act(x), dtype=np.float64)
        ok = bool(np.all(np.isfinite(a)) and np.allclose(a, b, atol=1e-4))
        return {"ok": ok, "tau": [float(v) for v in a[0]], "max_diff": float(np.max(np.abs(a - b)))}

    # faults ------------------------------------------------------------------------------------------------
    def corrupt_weights(self, mode: str, layer: int, count: int, rng) -> dict:
        raise ModelError(f"weight_corrupt needs a model with weights; {self.name!r} has none")

    def fgsm(self, obs: np.ndarray, eps: float) -> np.ndarray:
        raise ModelError(f"adv_obs needs a differentiable model with normalisation stats; {self.name!r} is not")

    def cuda_crash(self) -> None:
        raise ModelError("cuda_crash needs a CUDA worker")


# ------------------------------------------------------------------------------------------------ expert
class ExpertModel(Model):
    name = "expert"
    scripted = True

    def __init__(self, robot: RobotInfo):
        super().__init__(robot)
        self.sha256 = file_sha256(Path(__file__))  # the code is the model

    def act(self, obs):
        n, kin = self.n, self.robot.kin
        out = np.zeros((obs.shape[0], n))
        for i, o in enumerate(np.asarray(obs, dtype=np.float64)):
            q, dq, qr, dqr = o[0:n], o[n:2 * n], o[2 * n:3 * n], o[3 * n:4 * n]
            acc = EXPERT_KP * (qr - q) + EXPERT_KD * (dqr - dq)
            tau = np.asarray(kin.bias(q, dq)) + np.asarray(kin.mass(q)) @ acc
            out[i] = np.clip(tau, -self.robot.tau_max, self.robot.tau_max)
        return out


# ------------------------------------------------------------------------------------------------ neural
class NeuralModel(Model):
    differentiable = True
    has_weights = True

    def __init__(self, robot: RobotInfo, entry: dict, models_dir: Path, device: str, use_graphs: bool = True):
        super().__init__(robot)
        try:
            import torch  # noqa: PLC0415
        except Exception as e:
            raise ModelError(f"torch unavailable ({e}); use the GPU venv (contract §5.10)") from e
        try:
            from brain.train.arch import build  # noqa: PLC0415  (brain-train, contract §5.9)
        except Exception as e:
            raise ModelError(f"brain.train.arch unavailable ({type(e).__name__}: {e})") from e
        self.torch = torch
        self.name = entry["name"]
        self.arch = entry["arch"]
        self.entry = entry
        if int(entry["n"]) != robot.n or int(entry["obs_dim"]) != robot.obs_dim:
            raise ModelError(f"model {self.name} n/obs_dim {entry['n']}/{entry['obs_dim']} != robot "
                             f"{robot.n}/{robot.obs_dim}")
        f = (models_dir / entry["file"]) if not Path(entry["file"]).is_absolute() else Path(entry["file"])
        if not f.is_file():
            # registry paths may be repo-relative ("models/x.pt")
            f2 = models_dir.parent / entry["file"]
            if not f2.is_file():
                raise ModelError(f"weights file not found: {f}")
            f = f2
        sha = file_sha256(f)
        if sha != entry["sha256"]:
            raise ModelError(f"sha256 mismatch for {f}: file {sha[:12]} != registry {entry['sha256'][:12]}")
        self.sha256 = sha
        self.device = device
        torch.backends.cudnn.benchmark = False
        if device == "cpu":
            torch.set_num_threads(1)
        elif device.startswith("cuda"):
            if not torch.cuda.is_available():
                raise ModelError("device cuda requested but torch.cuda.is_available() is False")
            cap = torch.cuda.get_device_capability(torch.device(device))
            self.gpu_name = torch.cuda.get_device_name(torch.device(device))
            self.capability = cap
        self.net = build(self.arch).to(device).eval()
        sd = torch.load(f, map_location=device, weights_only=True)
        self.net.load_state_dict(sd)
        for p in self.net.parameters():
            p.requires_grad_(False)
        dt = torch.float32
        self.mean = torch.tensor(entry["obs_mean"], dtype=dt, device=device)
        self.std = torch.tensor(entry["obs_std"], dtype=dt, device=device)
        self.scale = torch.tensor(entry["act_scale"], dtype=dt, device=device)
        self.mean_np = np.asarray(entry["obs_mean"], dtype=np.float64)
        self.std_np = np.asarray(entry["obs_std"], dtype=np.float64)
        self.graphs: dict[int, tuple] = {}
        self.uses_graphs = bool(use_graphs and device.startswith("cuda"))
        if self.uses_graphs:
            for b in (1, 2):
                self._capture(b)

    def _fwd(self, x):
        return self.scale * self.torch.tanh(self.net((x - self.mean) / self.std))

    def _capture(self, b: int) -> None:
        torch = self.torch
        static_in = torch.zeros((b, self.obs_dim), dtype=torch.float32, device=self.device)
        pinned = torch.zeros((b, self.obs_dim), dtype=torch.float32).pin_memory()
        s = torch.cuda.Stream()
        s.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(s), torch.no_grad():
            for _ in range(3):
                self._fwd(static_in)
        torch.cuda.current_stream().wait_stream(s)
        g = torch.cuda.CUDAGraph()
        with torch.cuda.graph(g), torch.no_grad():
            static_out = self._fwd(static_in)
        out_pinned = torch.zeros(static_out.shape, dtype=torch.float32).pin_memory()
        self.graphs[b] = (g, static_in, static_out, pinned, out_pinned)

    def _net_act(self, obs: np.ndarray) -> np.ndarray:
        torch = self.torch
        b = obs.shape[0]
        if self.uses_graphs and b in self.graphs:
            g, sin, sout, pin, opin = self.graphs[b]
            pin.numpy()[:] = obs
            sin.copy_(pin, non_blocking=True)
            g.replay()
            opin.copy_(sout, non_blocking=False)   # blocking D2H = sync point; included in infer_us
            return opin.numpy().astype(np.float64)
        with torch.no_grad():
            x = torch.as_tensor(np.asarray(obs, dtype=np.float32), device=self.device)
            return self._fwd(x).cpu().numpy().astype(np.float64)   # .cpu() synchronises

    def act(self, obs):
        obs = np.asarray(obs, dtype=np.float32)
        y = self._net_act(obs)
        n = self.n
        g = np.stack([np.asarray(self.robot.kin.gravity(o[:n].astype(np.float64))) for o in obs])
        return g + y

    def ood(self, obs):
        z = (np.asarray(obs, dtype=np.float64) - self.mean_np) / self.std_np
        return np.sqrt(np.mean(z * z, axis=1))

    def weights_sha256(self) -> str:
        h = hashlib.sha256()
        for k, v in self.net.state_dict().items():
            h.update(k.encode())
            h.update(v.detach().cpu().contiguous().numpy().tobytes())
        return h.hexdigest()

    def corrupt_weights(self, mode, layer, count, rng):
        torch = self.torch
        weights = [(nm, p) for nm, p in self.net.named_parameters() if p.dim() >= 2]
        if not 0 <= layer < len(weights):
            raise ModelError(f"layer {layer} out of range 0..{len(weights) - 1}")
        nm, p = weights[layer]
        before = self.weights_sha256()
        flat = p.data.view(-1)               # in place: CUDA graphs see the same storage
        idx = rng.choice(flat.numel(), size=count, replace=False)
        idx_t = torch.as_tensor(idx, device=flat.device)
        old = flat[idx_t].detach().cpu().numpy().tolist()
        if mode == "nan":
            flat[idx_t] = float("nan")
        elif mode == "bitflip":
            iv = flat.view(torch.int32)
            iv[idx_t] = iv[idx_t] ^ (1 << 30)   # top exponent bit of fp32
        else:
            raise ModelError(f"mode {mode!r}")
        new = flat[idx_t].detach().cpu().numpy().tolist()
        if self.device.startswith("cuda"):
            torch.cuda.synchronize()
        return {"param": nm, "indices": [int(i) for i in idx], "old": [_fin(v) for v in old],
                "new": [_fin(v) for v in new], "sha256_before": before, "sha256_after": self.weights_sha256()}

    def fgsm(self, obs, eps):
        """FGSM in normalised observation space: z' = z + eps·sign(∇_z Σ y²), y = tanh-head output.

        The loss pushes the action toward saturation.  Returns raw (de-normalised) observations."""
        torch = self.torch
        x = torch.as_tensor(np.asarray(obs, dtype=np.float32), device=self.device)
        z = ((x - self.mean) / self.std).detach().requires_grad_(True)
        with torch.enable_grad():
            y = self.torch.tanh(self.net(z))
            (y * y).sum().backward()
        z2 = z.detach() + eps * torch.sign(z.grad)
        return (z2 * self.std + self.mean).detach().cpu().numpy()

    def cuda_crash(self):
        """Trigger a real device-side assert (out-of-bounds index) and synchronise.  The caller exits 70."""
        torch = self.torch
        if not self.device.startswith("cuda"):
            raise ModelError("cuda_crash needs a CUDA worker")
        t = torch.zeros(4, device=self.device)
        bad = torch.tensor([1 << 20], device=self.device)
        _ = t[bad]                     # out-of-bounds gather -> device-side assert
        torch.cuda.synchronize()


def _fin(v):
    return v if isinstance(v, float) and math.isfinite(v) else repr(v)


def load_registry(models_dir: Path) -> dict:
    p = models_dir / "registry.json"
    if not p.is_file():
        raise ModelError(f"model registry not found: {p}")
    return json.loads(p.read_text())


def load_model(name: str, *, robot: str | None, device: str, models_dir: Path | None = None,
               use_graphs: bool = True) -> Model:
    models_dir = Path(models_dir or os.environ.get("AEGIS_MODELS_DIR") or DEFAULT_MODELS_DIR)
    if name.startswith("moonshot:"):
        from .plugins import load as load_plugin  # noqa: PLC0415
        return load_plugin(name, robot=RobotInfo(robot or os.environ.get("AEGIS_ROBOT", "gen3")))
    if name == "expert":
        return ExpertModel(RobotInfo(robot or os.environ.get("AEGIS_ROBOT", "gen3")))
    reg = load_registry(models_dir)
    for e in reg.get("models", []):
        if e.get("name") == name:
            r = e.get("robot") or robot
            if robot and r != robot:
                raise ModelError(f"model {name} is for robot {r}, not {robot}")
            return NeuralModel(RobotInfo(r), e, models_dir, device, use_graphs)
    raise ModelError(f"model {name!r} not in {models_dir / 'registry.json'}")
