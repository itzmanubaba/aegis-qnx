#!/usr/bin/env bash
# Create host_sim/.venv-gpu (contract §5.10) and verify torch sees the Tesla P100 as sm_60.
# Usage: host_sim/brain/train/setup_gpu.sh [venv_dir]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST_SIM="$(cd "$HERE/../.." && pwd)"
VENV="${1:-$HOST_SIM/.venv-gpu}"
if [[ ! -x "$VENV/bin/python" ]]; then
    python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install --upgrade pip >/dev/null
"$VENV/bin/pip" install -r "$HOST_SIM/requirements-gpu.txt"
"$VENV/bin/python" - <<'PY'
import torch
assert torch.cuda.is_available(), "torch.cuda.is_available() is False"
cap = torch.cuda.get_device_capability(0)
arch = torch.cuda.get_arch_list()
print("torch", torch.__version__, "cuda", torch.version.cuda, "gpu0", torch.cuda.get_device_name(0), "cap", cap)
assert "sm_60" in arch, f"this torch build has no sm_60 kernels: {arch}"
a = torch.randn(1024, 1024, device="cuda:0")
err = (a @ a - (a.cpu() @ a.cpu()).cuda()).abs().max().item()
print("matmul max abs err vs CPU", err)
assert err < 1e-2
PY
