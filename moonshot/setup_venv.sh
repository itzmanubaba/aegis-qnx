#!/usr/bin/env bash
# Create the moonshot venv (outside the repo). Separate from host_sim/.venv (no torch) and from
# host_sim/.venv-gpu (owned by brain-train) so installing transformers never disturbs another stream.
set -euo pipefail
VENV="${AEGIS_MOONSHOT_VENV:-$HOME/.cache/aegis-moonshot/venv}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
python3 -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q --index-url https://download.pytorch.org/whl/cu126 "torch==2.14.1+cu126"
grep -v '^torch' "$HERE/requirements.d/moonshot.txt" | grep -v '^#' | xargs "$VENV/bin/pip" install -q
"$VENV/bin/python" -c "import torch; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_capability(0) if torch.cuda.is_available() else None)"
