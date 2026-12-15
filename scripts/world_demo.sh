#!/usr/bin/env bash
# Live v2 world demo (contract §6.1 world-demo / qnx-world-demo):
#   brain (python -m brain.serve.supervisor) + plantd (python -m world.scenarios.plantd) + dashboard on
#   127.0.0.1:${AEGIS_DASH_PORT:-8080}, against the qnx-core Linux mock (--target mock) or the deployed QNX
#   guest (--target qnx; integrator only, after `make deploy`).
#
#   ./scripts/world_demo.sh --target mock|qnx [--scenario bedside_efast] [--model expert] [--robot gen3] [--seed 0]
#
# Mock: the qnx-core Linux mock is started by `verify_world.py mock-serve` (per-run shm name, fresh keys, ephemeral
# port, own process group) and announces itself in $AEGIS_RUN_DIR/target.json; the dashboard is started with
# --run-dir and discovers target, plantd and brain from that directory (§5.12 "discovery from the run dir").
# Everything this script starts runs in its own process group and is killed by pid on exit.
# Exits 3 listing what is missing if the v2 world components are not on this tree.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"
PY="$(aegis_python)"

TARGET=""; SCENARIO="bedside_efast"; MODEL="${AEGIS_MODEL:-expert}"; ROBOT="${AEGIS_ROBOT:-}"; SEED=0
need_val() { [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || { echo "ERROR: $1 needs a value" >&2; exit 2; }; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) need_val "$@"; TARGET="$2"; shift 2 ;;
    --scenario) need_val "$@"; SCENARIO="$2"; shift 2 ;;
    --model) need_val "$@"; MODEL="$2"; shift 2 ;;
    --robot) need_val "$@"; ROBOT="$2"; shift 2 ;;
    --seed) need_val "$@"; SEED="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "ERROR: unknown argument '$1' (see --help)" >&2; exit 2 ;;
  esac
done
[[ "$TARGET" =~ ^(mock|qnx)$ ]] || { echo "ERROR: --target mock|qnx is required" >&2; exit 2; }
[[ "$SEED" =~ ^[0-9]+$ ]] || { echo "ERROR: --seed must be a non-negative integer" >&2; exit 2; }
case "$SCENARIO" in bedside_efast|efast_no_humans) ROBOT="${ROBOT:-gen3}" ;; legacy_pendulum) ROBOT="${ROBOT:-planar2}" ;;
  *) echo "ERROR: unknown scenario '$SCENARIO'" >&2; exit 2 ;; esac
[[ "$ROBOT" =~ ^(gen3|planar2)$ ]] || { echo "ERROR: --robot must be gen3 or planar2" >&2; exit 2; }

# Preflight: same component list as the verifier (one source of truth).
if ! MISSING="$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import verify_world as v; m = v.preflight(sys.argv[2]); print("\n".join(m)); sys.exit(1 if m else 0)' \
      "$AEGIS_ROOT/scripts" "$TARGET")"; then
  echo "v2 world components missing on this tree; nothing was started (exit 3):" >&2
  while IFS= read -r m; do echo "  - $m" >&2; done <<<"$MISSING"
  echo "For the shipped v1 dashboard use: make mock-demo" >&2
  exit 3
fi

RID="$("$PY" "$AEGIS_ROOT/scripts/evidence_manifest.py" run-id)"
export AEGIS_RUN_DIR="${AEGIS_RUN_DIR:-$AEGIS_ROOT/host_sim/runs/$RID}"
mkdir -p "$AEGIS_RUN_DIR"; chmod 700 "$AEGIS_RUN_DIR"
if [[ "$TARGET" == mock ]]; then
  KEYTMP="$(mktemp -d)"; "$AEGIS_ROOT/scripts/aegis_keys.sh" gen "$KEYTMP/k" >/dev/null
  export AEGIS_KEY_DIR="$KEYTMP/k"
else
  export AEGIS_KEY_DIR="${AEGIS_KEY_DIR:-$HOME/.config/aegis-qnx/keys}"
  "$AEGIS_ROOT/scripts/aegis_keys.sh" check "$AEGIS_KEY_DIR"
fi
PIDS=()
cleanup() {
  local p
  for p in "${PIDS[@]}"; do kill -TERM -- "-$p" 2>/dev/null || true; done
  sleep 1
  for p in "${PIDS[@]}"; do kill -KILL -- "-$p" 2>/dev/null || true; done
  [[ -n "${KEYTMP:-}" ]] && rm -rf -- "$KEYTMP"
}
trap cleanup EXIT INT TERM
start() { local name="$1"; shift; setsid "$@" </dev/null >>"$AEGIS_RUN_DIR/$name.log" 2>&1 & PIDS+=($!); echo "  $name pid $! (log $AEGIS_RUN_DIR/$name.log)"; }

echo "=== world demo: $SCENARIO on $TARGET ($ROBOT, model $MODEL, seed $SEED), run dir $AEGIS_RUN_DIR ==="
[[ "$TARGET" == mock ]] && echo "    LINUX MOCK TARGET — NOT QNX"
DEV="cpu"; [[ "$MODEL" != expert ]] && DEV="cuda:${AEGIS_GPU_POLICY:-0}"
PORTS="${AEGIS_POLICY_PORTS:-5570,5571}"
cd "$AEGIS_ROOT/host_sim"
if [[ "$TARGET" == mock ]]; then
  start mock "$PY" "$AEGIS_ROOT/scripts/verify_world.py" mock-serve --robot "$ROBOT" --key-dir "$AEGIS_KEY_DIR" \
    --run-dir "$AEGIS_RUN_DIR"
  for _ in $(seq 1 100); do [[ -f "$AEGIS_RUN_DIR/target.json" ]] && break; sleep 0.1; done
  [[ -f "$AEGIS_RUN_DIR/target.json" ]] || { echo "ERROR: mock target did not come up (see mock.log)" >&2; exit 1; }
  ADDR="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["addr"])' "$AEGIS_RUN_DIR/target.json")"
else
  ADDR="${AEGIS_QNX_ADDR:-127.0.0.1:5555}"
fi
# a neural model needs torch: the GPU venv (contract §5.10); the CPU venv has none (integrator fix: the brain
# crash-looped with "torch unavailable" when a neural model was started from host_sim/.venv)
BPY="$PY"
if [[ "$MODEL" != expert && -x "$AEGIS_ROOT/host_sim/.venv-gpu/bin/python" ]]; then BPY="$AEGIS_ROOT/host_sim/.venv-gpu/bin/python"; fi
start brain "$BPY" -m brain.serve.supervisor --model "$MODEL" --device "$DEV" --ports "$PORTS" \
  --key-dir "$AEGIS_KEY_DIR" --run-dir "$AEGIS_RUN_DIR"
for _ in $(seq 1 600); do [[ -S "$AEGIS_RUN_DIR/brain.ctl" ]] && break; sleep 0.1; done
POLICY="127.0.0.1:${PORTS//,/,127.0.0.1:}"
if [[ "$TARGET" == qnx ]]; then TLABEL="QNX OS 8.0 TARGET (QEMU/KVM guest)"; else TLABEL="LINUX MOCK TARGET — NOT QNX"; fi
start plantd "$PY" -m world.scenarios.plantd --robot "$ROBOT" --scenario "$SCENARIO" --target "$ADDR" \
  --key-dir "$AEGIS_KEY_DIR" --run-dir "$AEGIS_RUN_DIR" --policy "$POLICY" --seed "$SEED" --target-label "$TLABEL"
start dashboard "$PY" dashboard_server.py --target "$TARGET" --run-dir "$AEGIS_RUN_DIR" --key-dir "$AEGIS_KEY_DIR" \
  --port "${AEGIS_DASH_PORT:-8080}"
echo "  dashboard: http://127.0.0.1:${AEGIS_DASH_PORT:-8080}/   target $ADDR"
echo "  Ctrl-C stops everything this script started."
wait -n "${PIDS[@]}" || true
echo "a component exited; stopping the demo (see logs in $AEGIS_RUN_DIR)"
