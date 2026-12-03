#!/usr/bin/env bash
# AEGIS-QNX end-to-end verification.
#
#   ./scripts/verify_e2e.sh            against the live QNX OS 8.0 QEMU guest (after deploy_and_run.sh)
#   ./scripts/verify_e2e.sh --mock     against the Linux mock target (TEST ONLY, no QNX SDP needed)
#
# Exits non-zero unless every functional safety invariant holds, including
# ZERO joint-limit violations on the protected arm during rogue torque + slay -9 failover.
# Evidence is written to codelab/evidence/<qnx|mock>/.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"
PY="$(aegis_python)"

MODE=qnx
[[ "${1:-}" == "--mock" ]] && MODE=mock
EVID="$AEGIS_ROOT/codelab/evidence/$MODE"
mkdir -p "$EVID"
STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
pass() { echo "  [PASS] $*"; }
fail() { echo "  [FAIL] $*"; exit 1; }

echo "=== AEGIS-QNX E2E verification ($MODE) $STAMP ==="

if [[ "$MODE" == "qnx" ]]; then
  echo "[1] QNX OS version"
  qnx_wait_ssh 30 || fail "guest not reachable (./scripts/qnx_vm.sh start; ./scripts/deploy_and_run.sh)"
  UNAME="$(qnx_ssh 'uname -a')"; echo "  $UNAME"
  [[ "$UNAME" == QNX* ]] || fail "target is not QNX"
  echo "$UNAME" > "$EVID/uname.txt"; pass "target runs QNX"

  echo "[2] Safety stack processes (pidin: thread priority + scheduling policy)"
  qnx_ssh "pidin | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'" | tee "$EVID/pidin_before.txt"
  grep -q safety_supervisor "$EVID/pidin_before.txt" || fail "safety_supervisor not running (run deploy_and_run.sh)"
  grep -q shadow_controller "$EVID/pidin_before.txt" || fail "shadow_controller not running"
  pass "aegis_resmgr + safety_supervisor + shadow_controller running"

  echo "[3] /dev/aegis/status (native resource manager)"
  qnx_ssh "ls -l /dev/aegis" | tee "$EVID/ls_dev_aegis.txt"
  # The stack is self-healing (fence -> holdover -> respawn), so allow it to settle.
  ok=0
  for _ in $(seq 1 15); do
    qnx_ssh "cat /dev/aegis/status" > "$EVID/status_before.json" || true
    if "$PY" -c "import json,sys; s=json.load(open(sys.argv[1])); sys.exit(0 if s['active_role']=='PRIMARY' and s['shadow_alive'] and not s['shadow_active'] else 1)" \
         "$EVID/status_before.json" 2>/dev/null; then ok=1; break; fi
    sleep 1
  done
  cat "$EVID/status_before.json"
  [[ $ok -eq 1 ]] || fail "status JSON: PRIMARY active + shadow armed expected"
  pass "status JSON valid, PRIMARY in control, N+1 shadow armed"

  echo "[4] /dev/aegis/estop latch + release"
  E="$(qnx_ssh 'echo 1 > /dev/aegis/estop; cat /dev/aegis/estop; echo 0 > /dev/aegis/estop; cat /dev/aegis/estop' | tr -d '\r' | tr '\n' ' ')"
  echo "  read-back: $E"
  [[ "$E" == "1 0 " ]] || fail "estop read-back expected '1 0', got '$E'"
  pass "estop latches and releases through the resource manager"
  qnx_ssh "echo RESET_COUNTERS > /dev/aegis/cmd; cat /dev/aegis/cmd"
  TARGET_ARGS=(--target qnx --port "$QNX_HOST_UDP_PORT" --drive-timeout-ms "$AEGIS_DRIVE_TIMEOUT_MS")
  echo "  timing profile: $AEGIS_TIMING_PROFILE (CBF latency budget ${AEGIS_LATENCY_MS} ms, shadow hang fence ${AEGIS_HANG_MS} ms, drive timeout ${AEGIS_DRIVE_TIMEOUT_MS} ms)"
  echo "$AEGIS_TIMING_PROFILE latency_ms=$AEGIS_LATENCY_MS hang_ms=$AEGIS_HANG_MS drive_timeout_ms=$AEGIS_DRIVE_TIMEOUT_MS" > "$EVID/timing_profile.txt"
else
  echo "[1-4] Linux mock target (QNX API shim) -- TEST ONLY, not QNX evidence"
  make -C "$AEGIS_ROOT/qnx_target" host >/dev/null
  uname -a > "$EVID/uname.txt"
  TARGET_ARGS=(--target mock --start-mock)
fi

echo "[5] Physics scenario: CRC faults, rogue torque + slay -9 failover, respawn, freeze, estop, chaos_hog"
set +e
"$PY" "$AEGIS_ROOT/host_sim/plant_bridge.py" "${TARGET_ARGS[@]}" --backend mujoco --scenario full --assert \
  --print-every 1.0 --json "$EVID/e2e_result.json" | tee "$EVID/e2e_console.txt"
RC=${PIPESTATUS[0]}
set -e
[[ $RC -eq 0 ]] || fail "functional safety invariants violated (see $EVID/e2e_console.txt)"
pass "all functional safety invariants hold (zero joint-limit violations on the protected arm)"

echo "[6] slog2 audit trail"
if [[ "$MODE" == "qnx" ]]; then
  qnx_ssh "slog2info 2>/dev/null | grep -E 'aegis_(primary|shadow|resmgr)'" > "$EVID/slog2info.txt" || true
  qnx_ssh "cat /dev/aegis/status" > "$EVID/status_after.json"
  qnx_ssh "pidin | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'" > "$EVID/pidin_after.txt" || true
else
  cp "${AEGIS_MOCK_DIR:-/tmp/aegis_mock}/slog2.log" "$EVID/slog2info.txt"
fi
grep -E 'PROMOTED|posix_spawn|HANDOVER|CBF_CLAMP|WATCHDOG|ESTOP' "$EVID/slog2info.txt" | tail -n 25 || true
for needle in "PROMOTED" "posix_spawn" "HANDOVER" "WATCHDOG" "ESTOP"; do
  grep -q "$needle" "$EVID/slog2info.txt" || fail "slog2 audit trail is missing '$needle'"
done
pass "slog2 audit trail records failover (SLOG2_CRITICAL), respawn, handover, watchdog, estop"

echo "=== AEGIS-QNX E2E VERIFICATION PASSED ($MODE) -- evidence in ${EVID#$AEGIS_ROOT/} ==="
