"""Policy network architectures (contract §5.9).  ``build(arch_str)`` is imported by brain-serve.

Arch string grammar: ``mlp:<in>-<h1>-<h2>-...-<out>:<act>``, e.g. ``mlp:40-256-256-256-7:elu``.
The network maps a *normalised* observation to an unbounded vector ``u``; the policy head (contract §5.9) is

    tau_ai = gravity(q) + act_scale * tanh(u),   u = net((obs - obs_mean) / obs_std)

``PolicyHead`` applies that head in torch; ``numpy_forward`` is a dependency-free CPU forward pass used by the
rollout workers and by the reproducibility test (bit-for-bit independent of CUDA).
"""
from __future__ import annotations

import numpy as np

ACTS = ("relu", "elu", "tanh", "silu")


def parse(arch_str: str) -> tuple[list[int], str]:
    kind, dims, act = arch_str.split(":")
    if kind != "mlp":
        raise ValueError(f"unknown arch kind {kind!r}")
    if act not in ACTS:
        raise ValueError(f"unknown activation {act!r}")
    sizes = [int(x) for x in dims.split("-")]
    if len(sizes) < 2 or min(sizes) < 1:
        raise ValueError(f"bad layer sizes {dims!r}")
    return sizes, act


def build(arch_str: str):
    """Return an untrained ``torch.nn.Module`` for ``arch_str`` (fp32)."""
    import torch.nn as nn

    sizes, act = parse(arch_str)
    act_cls = {"relu": nn.ReLU, "elu": nn.ELU, "tanh": nn.Tanh, "silu": nn.SiLU}[act]
    layers: list = []
    for i in range(len(sizes) - 1):
        layers.append(nn.Linear(sizes[i], sizes[i + 1]))
        if i < len(sizes) - 2:
            layers.append(act_cls())
    return nn.Sequential(*layers)


class PolicyHead:
    """Wraps a net with the registry's normalisation and the residual-gravity tanh head (torch)."""

    def __init__(self, net, obs_mean, obs_std, act_scale):
        import torch

        dev = next(net.parameters()).device
        self.net = net
        self.mean = torch.as_tensor(np.asarray(obs_mean, np.float32), device=dev)
        self.std = torch.as_tensor(np.asarray(obs_std, np.float32), device=dev)
        self.scale = torch.as_tensor(np.asarray(act_scale, np.float32), device=dev)

    def residual(self, obs):
        import torch

        return self.scale * torch.tanh(self.net((obs - self.mean) / self.std))

    def __call__(self, obs, gravity):
        return gravity + self.residual(obs)


def state_to_numpy(state_dict) -> list[tuple[np.ndarray, np.ndarray]]:
    keys = sorted({k.rsplit(".", 1)[0] for k in state_dict}, key=lambda s: int(s))
    return [(state_dict[f"{k}.weight"].detach().cpu().numpy().astype(np.float64),
             state_dict[f"{k}.bias"].detach().cpu().numpy().astype(np.float64)) for k in keys]


def numpy_forward(layers, act: str, x: np.ndarray) -> np.ndarray:
    h = np.asarray(x, np.float64)
    for i, (w, b) in enumerate(layers):
        h = h @ w.T + b
        if i < len(layers) - 1:
            if act == "relu":
                h = np.maximum(h, 0.0)
            elif act == "elu":
                h = np.where(h > 0, h, np.expm1(np.minimum(h, 0.0)))
            elif act == "tanh":
                h = np.tanh(h)
            elif act == "silu":
                h = h / (1.0 + np.exp(-h))
    return h


class NumpyPolicy:
    """CPU policy from plain arrays (no torch): used inside rollout workers and evaluation."""

    def __init__(self, arch_str, layers, obs_mean, obs_std, act_scale):
        self.sizes, self.act = parse(arch_str)
        self.layers = layers
        self.mean = np.asarray(obs_mean, np.float64)
        self.std = np.asarray(obs_std, np.float64)
        self.scale = np.asarray(act_scale, np.float64)

    def raw(self, obs):
        return numpy_forward(self.layers, self.act, (np.asarray(obs, np.float64) - self.mean) / self.std)

    def residual(self, obs):
        return self.scale * np.tanh(self.raw(obs))

    def torque(self, obs, gravity):
        return np.asarray(gravity) + self.residual(obs)


def numpy_input_grad(layers, act: str, x: np.ndarray, g_out: np.ndarray) -> np.ndarray:
    """d(g_out · net(x))/dx by manual backprop (used for FGSM in evaluation; no torch needed)."""
    h = np.asarray(x, np.float64)
    pre = []
    for i, (w, b) in enumerate(layers):
        z = h @ w.T + b
        if i < len(layers) - 1:
            pre.append(z)
            h = _act(act, z)
        else:
            h = z
    g = np.asarray(g_out, np.float64)
    for i in range(len(layers) - 1, -1, -1):
        w, _ = layers[i]
        if i < len(layers) - 1:
            g = g * _dact(act, pre[i])
        g = g @ w
    return g


def _act(act, z):
    if act == "relu":
        return np.maximum(z, 0.0)
    if act == "elu":
        return np.where(z > 0, z, np.expm1(np.minimum(z, 0.0)))
    if act == "tanh":
        return np.tanh(z)
    return z / (1.0 + np.exp(-z))


def _dact(act, z):
    if act == "relu":
        return (z > 0).astype(np.float64)
    if act == "elu":
        return np.where(z > 0, 1.0, np.exp(np.minimum(z, 0.0)))
    if act == "tanh":
        return 1.0 - np.tanh(z) ** 2
    s = 1.0 / (1.0 + np.exp(-z))
    return s * (1 + z * (1 - s))
