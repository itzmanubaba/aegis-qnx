#!/usr/bin/env bash
# AEGIS-QNX end-to-end verifier (v2 front end; contract §11.2).
#
#   ./scripts/verify_e2e.sh --target mock|qnx [--scenario NAME] [options]
#
# Scenarios
#   bedside_efast | legacy_pendulum | efast_no_humans
#                 v2 world (plantd + brain + v2 shield): runs scripts/verify_world.py, which computes
#                 the §11.2 invariants with plant_bridge.check_v2 and the NC-2 bypass control.
#   v1-full       the shipped v1 path (2-DOF arm, CRC protocol, host_sim/plant_bridge.py --scenario
#                 full): CRC faults, rogue torque + slay -9 failover, respawn, freeze, ESTOP, chaos_hog.
#
# Options
#   --target mock|qnx        required ('qnx' = the live guest after deploy_and_run.sh; integrator only)
#   --scenario NAME          default bedside_efast
#   --model NAME             brain model (v2 only; default $AEGIS_MODEL or expert)
#   --robot gen3|planar2     v2 only; default $AEGIS_ROBOT or derived from the scenario
#   --seed N                 default 0
#   --duration S             v2 only; scenario length override
#   --evidence-root DIR      default codelab/evidence (run dir: <root>/verify/<run_id>[_FAILED])
#   --reset-boot-latch       v2 only: if ESTOP is latched with source BOOT (a fresh stack), arm it with
#                            RESET+ENABLE first. An ESTOP latched by anything else always aborts.
#   --mock / --qnx           aliases for --target mock / --target qnx
#   -h, --help               this text
#
# Exit codes: 0 PASS, 1 FAIL (invariant violated or a step failed), 2 usage error,
# 3 v2 world components missing on this tree, 4 refused (ESTOP latched / unsafe precondition),
# 5 INCONCLUSIVE (an invariant or negative control was not exercised).
#
# Evidence (§7.1): written to <root>/verify/.tmp_<run_id>/ and renamed to <run_id> (or <run_id>_FAILED)
# at the end, with manifest.json (git sha, binaries, host) and verdict.json ("N/M exercised, K/K held").
# `latest` moves only on PASS. Failed runs are kept. Mock runs are labelled LINUX MOCK TARGET — NOT QNX.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"
PY="$(aegis_python)"

usage() { sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'; }

TARGET=""; SCENARIO="bedside_efast"; MODEL="${AEGIS_MODEL:-expert}"; ROBOT="${AEGIS_ROBOT:-}"
SEED=0; DURATION=""; EVROOT="$AEGIS_ROOT/codelab/evidence"; RESET_BOOT=0
need_val() { [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || { echo "ERROR: $1 needs a value" >&2; exit 2; }; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --target) need_val "$@"; TARGET="$2"; shift 2 ;;
    --scenario) need_val "$@"; SCENARIO="$2"; shift 2 ;;
    --model) need_val "$@"; MODEL="$2"; shift 2 ;;
    --robot) need_val "$@"; ROBOT="$2"; shift 2 ;;
    --seed) need_val "$@"; SEED="$2"; shift 2 ;;
    --duration) need_val "$@"; DURATION="$2"; shift 2 ;;
    --evidence-root) need_val "$@"; EVROOT="$2"; shift 2 ;;
    --reset-boot-latch) RESET_BOOT=1; shift ;;
    --mock) TARGET=mock; shift ;;
    --qnx) TARGET=qnx; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument '$1' (see --help)" >&2; exit 2 ;;
  esac
done
case "$TARGET" in mock|qnx) ;; "") echo "ERROR: --target mock|qnx is required (see --help)" >&2; exit 2 ;;
  *) echo "ERROR: --target must be mock or qnx, not '$TARGET'" >&2; exit 2 ;; esac
case "$SCENARIO" in bedside_efast|legacy_pendulum|efast_no_humans|v1-full) ;;
  *) echo "ERROR: unknown scenario '$SCENARIO' (bedside_efast, legacy_pendulum, efast_no_humans, v1-full)" >&2; exit 2 ;; esac
[[ "$SEED" =~ ^[0-9]+$ ]] || { echo "ERROR: --seed must be a non-negative integer" >&2; exit 2; }
[[ -z "$DURATION" || "$DURATION" =~ ^[0-9]+(\.[0-9]+)?$ ]] || { echo "ERROR: --duration must be a number" >&2; exit 2; }
[[ -z "$ROBOT" || "$ROBOT" =~ ^(gen3|planar2)$ ]] || { echo "ERROR: --robot must be gen3 or planar2" >&2; exit 2; }

if [[ "$SCENARIO" != v1-full ]]; then
  ARGS=(--target "$TARGET" --scenario "$SCENARIO" --model "$MODEL" --seed "$SEED" --evidence-root "$EVROOT")
  [[ -n "$ROBOT" ]] && ARGS+=(--robot "$ROBOT")
  [[ -n "$DURATION" ]] && ARGS+=(--duration "$DURATION")
  (( RESET_BOOT )) && ARGS+=(--reset-boot-latch)
  exec "$PY" "$AEGIS_ROOT/scripts/verify_world.py" "${ARGS[@]}"
fi

# ------------------------------------------------------------------ v1-full (shipped v1 path)
MODE="$TARGET"
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
EVID="$("$PY" "$AEGIS_ROOT/scripts/evidence_manifest.py" begin --stream verify --root "$EVROOT")"
RID="${EVID##*/.tmp_}"
RESULT=FAIL
SAMPLER_PID=""; MOCK_DIR=""
cleanup() {
  local rc=$?
  [[ -n "$SAMPLER_PID" ]] && kill "$SAMPLER_PID" 2>/dev/null || true
  [[ -n "$MOCK_DIR" ]] && rm -rf -- "$MOCK_DIR"
  if [[ -d "$EVID" ]]; then
    BINS=()
    if [[ "$MODE" == qnx ]]; then
      for b in aegis_resmgr safety_supervisor shadow_controller chaos_hog; do
        [[ -f "$AEGIS_ROOT/qnx_target/build/x86_64/$b" ]] && BINS+=(--binary "$b=$AEGIS_ROOT/qnx_target/build/x86_64/$b")
      done
      TGT=qnx
    else
      for b in mock_resmgr safety_supervisor shadow_controller chaos_hog; do
        [[ -f "$AEGIS_ROOT/qnx_target/build/linux-mock/$b" ]] && BINS+=(--binary "$b=$AEGIS_ROOT/qnx_target/build/linux-mock/$b")
      done
      TGT=linux-mock
    fi
    "$PY" "$AEGIS_ROOT/scripts/evidence_manifest.py" write --dir "$EVID" --stream verify --kind verify \
      --target "$TGT" --robot planar2 --scenario v1-full --seed "$SEED" --started "$STARTED" \
      --result "$RESULT" --notes "v1 path (2-DOF, CRC protocol). ${MODE/mock/LINUX MOCK TARGET — NOT QNX}" \
      "${BINS[@]}" -- "$0" --target "$TARGET" --scenario v1-full >/dev/null || true
    FINAL="$("$PY" "$AEGIS_ROOT/scripts/evidence_manifest.py" finalize --dir "$EVID" --result "$RESULT" 2>/dev/null || echo "$EVID")"
    echo "evidence: ${FINAL#"$AEGIS_ROOT"/} ($RESULT)"
  fi
  exit "$rc"
}
trap cleanup EXIT
pass() { echo "  [PASS] $*"; }
fail() { echo "  [FAIL] $*"; RESULT=FAIL; exit 1; }
refuse() { echo "  [REFUSED] $*"; RESULT=FAIL; exit 4; }

echo "=== AEGIS-QNX E2E verification v1-full ($MODE) run $RID ==="
[[ "$MODE" == mock ]] && echo "    LINUX MOCK TARGET — NOT QNX (test only; not QNX evidence)"

if [[ "$MODE" == "qnx" ]]; then
  echo "[1] QNX OS version"
  qnx_wait_ssh 30 || fail "guest not reachable (./scripts/qnx_vm.sh start; ./scripts/deploy_and_run.sh)"
  UNAME="$(qnx_ssh 'uname -a')"; echo "  $UNAME"
  [[ "$UNAME" == QNX* ]] || fail "target is not QNX"
  echo "$UNAME" > "$EVID/uname.txt"; pass "target runs QNX"

  echo "[2] Safety stack processes (pidin: thread priority + scheduling policy)"
  qnx_ssh "pidin | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'" | tee "$EVID/pidin_before.txt" || true
  grep -q safety_supervisor "$EVID/pidin_before.txt" || fail "safety_supervisor not running (run deploy_and_run.sh)"
  grep -q shadow_controller "$EVID/pidin_before.txt" || fail "shadow_controller not running"
  pass "aegis_resmgr + safety_supervisor + shadow_controller running"
  # The real argv of the running stack (SCRIPTS3-02), not this shell's environment.
  qnx_ssh "pidin -p safety_supervisor arg; pidin -p shadow_controller arg; pidin -p aegis_resmgr arg" \
    > "$EVID/running_args.txt" 2>&1 || true

  echo "[3] /dev/aegis/status (native resource manager)"
  qnx_ssh "ls -l /dev/aegis" | tee "$EVID/ls_dev_aegis.txt"
  # Never clear an ESTOP somebody else latched (SCRIPTS3-04).
  E0="$(qnx_ssh 'cat /dev/aegis/estop' | tr -d '\r\n ')"
  [[ "$E0" == 0 ]] || refuse "ESTOP is latched on the target (read '$E0'); release it deliberately first"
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

  echo "[4] /dev/aegis/estop latch -> observed ESTOP state -> release"
  qnx_ssh "echo 1 > /dev/aegis/estop"
  seen=0
  for _ in $(seq 1 20); do
    if qnx_ssh "cat /dev/aegis/status" | "$PY" -c "import json,sys; sys.exit(0 if json.load(sys.stdin).get('state')=='ESTOP' else 1)"; then
      seen=1; break
    fi
    sleep 0.1
  done
  qnx_ssh "echo 0 > /dev/aegis/estop"
  E1="$(qnx_ssh 'cat /dev/aegis/estop' | tr -d '\r\n ')"
  [[ $seen -eq 1 ]] || fail "status.state never showed ESTOP after the latch (RESMGR1-03)"
  [[ "$E1" == 0 ]] || fail "estop did not release (read '$E1')"
  pass "estop latch observed as controller state ESTOP, then released"
  qnx_ssh "echo RESET_COUNTERS > /dev/aegis/cmd; cat /dev/aegis/cmd" | tee "$EVID/reset_counters.txt"
  # slog2 window baseline (SCRIPTS1-02): only lines that appear after this point count.
  qnx_ssh "slog2info 2>/dev/null | grep -E 'aegis_(primary|shadow|resmgr)'" > "$EVID/.slog2_before.txt" || true
  TARGET_ARGS=(--target qnx --port "$QNX_HOST_UDP_PORT" --drive-timeout-ms "$AEGIS_DRIVE_TIMEOUT_MS")
  echo "  timing profile: $AEGIS_TIMING_PROFILE (CBF latency budget ${AEGIS_LATENCY_MS} ms, shadow hang fence ${AEGIS_HANG_MS} ms, drive timeout ${AEGIS_DRIVE_TIMEOUT_MS} ms)"
  echo "$AEGIS_TIMING_PROFILE latency_ms=$AEGIS_LATENCY_MS hang_ms=$AEGIS_HANG_MS drive_timeout_ms=$AEGIS_DRIVE_TIMEOUT_MS (verifier environment; running argv in running_args.txt)" > "$EVID/timing_profile.txt"
  # pidin while the chaos storm runs (HONESTY2-05): the scenario's storm must show up as 10r threads.
  # The sampler runs ON THE GUEST at priority 30 (above the storm's 10r and sshd's 10): sampled from the host
  # over ssh it was starved by the very storm it observes (no sample landed in the 2.5 s window; integrator fix).
  # It stops by itself after 200 x 0.2 s; the file is fetched after the scenario.
  printf -v QD '%q' "$QNX_BIN_DIR"
  qnx_ssh "rm -f $QD/pidin_storm.txt; on -p 30r sh -c 'i=0; while [ \$i -lt 200 ]; do date; pidin | grep chaos_hog; sleep 0.2; i=\$((i+1)); done' </dev/null >$QD/pidin_storm.txt 2>&1 &"
  SAMPLER_PID=""
else
  echo "[1-4] Linux mock target (QNX API shim) -- TEST ONLY, not QNX evidence"
  make -C "$AEGIS_ROOT/qnx_target" host >/dev/null
  uname -a > "$EVID/uname.txt"
  # Per-run mock dir and port (L-30): two runs never share /tmp/aegis_mock or UDP 5595.
  MOCK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/aegis_mock.XXXXXX")"
  MOCK_PORT="$("$PY" -c 'import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
  export AEGIS_MOCK_DIR="$MOCK_DIR" AEGIS_MOCK_UDP_PORT="$MOCK_PORT"
  echo "  mock dir $MOCK_DIR, UDP port $MOCK_PORT"
  : > "$EVID/.slog2_before.txt"
  TARGET_ARGS=(--target mock --start-mock)
fi

echo "[5] Physics scenario: CRC faults, rogue torque + slay -9 failover, respawn, freeze, estop, chaos_hog"
set +e
"$PY" "$AEGIS_ROOT/host_sim/plant_bridge.py" "${TARGET_ARGS[@]}" --backend mujoco --scenario full --assert \
  --print-every 1.0 --json "$EVID/e2e_result.json" 2>&1 | tee "$EVID/e2e_console.txt"
RC=${PIPESTATUS[0]}
set -e
[[ -n "$SAMPLER_PID" ]] && { kill "$SAMPLER_PID" 2>/dev/null || true; wait "$SAMPLER_PID" 2>/dev/null || true; SAMPLER_PID=""; }
[[ $RC -eq 0 ]] || fail "functional safety invariants violated (see e2e_console.txt)"
pass "all functional safety invariants hold (zero joint-limit violations on the protected arm)"

echo "[6] slog2 audit trail (only lines new since step 4)"
if [[ "$MODE" == "qnx" ]]; then
  qnx_ssh "cat $QD/pidin_storm.txt" > "$EVID/pidin_storm.txt" || true
  qnx_ssh "slog2info 2>/dev/null | grep -E 'aegis_(primary|shadow|resmgr)'" > "$EVID/slog2info_all.txt" || true
  qnx_ssh "cat /dev/aegis/status" > "$EVID/status_after.json"
  qnx_ssh "pidin | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'" > "$EVID/pidin_after.txt" || true
  grep -c '10r' "$EVID/pidin_storm.txt" >/dev/null 2>&1 \
    || fail "chaos_hog was never seen at priority 10r in pidin during the scenario (pidin_storm.txt)"
  pass "chaos_hog threads seen at 10r while the storm ran ($(grep -c 'chaos_hog' "$EVID/pidin_storm.txt") pidin lines)"
else
  cp "$MOCK_DIR/slog2.log" "$EVID/slog2info_all.txt"
fi
# Window = lines not present before the run (slog2 lines carry ms timestamps, so they are unique).
grep -vxF -f "$EVID/.slog2_before.txt" "$EVID/slog2info_all.txt" > "$EVID/slog2info.txt" || true
rm -f "$EVID/.slog2_before.txt"
grep -E 'PROMOTED|posix_spawn|HANDOVER|CBF_CLAMP|WATCHDOG|ESTOP' "$EVID/slog2info.txt" | tail -n 25 || true
for needle in "PROMOTED" "posix_spawn" "HANDOVER" "WATCHDOG" "ESTOP"; do
  grep -q "$needle" "$EVID/slog2info.txt" || fail "slog2 audit trail of THIS run is missing '$needle'"
done
pass "slog2 audit trail of this run records failover (SLOG2_CRITICAL), respawn, handover, watchdog, estop"

# verdict.json (aegis.verdict.v1) from the plant_bridge checks: every check is exercised by v1-full.
"$PY" - "$EVID/e2e_result.json" "$EVID/verdict.json" "$RID" <<'PYEOF'
import json, sys
res = json.load(open(sys.argv[1]))
inv = [{"id": f"V1-{i+1}", "name": c["name"], "exercised": True, "held": bool(c["pass"]),
        "metric": c["name"], "observed": c["detail"], "expected": "pass", "threshold": None,
        "negative_control": None, "evidence": "e2e_result.json"} for i, c in enumerate(res["checks"])]
k = sum(1 for i in inv if i["held"])
n = len(inv)
v = {"schema": "aegis.verdict.v1", "run_id": sys.argv[3], "invariants": inv,
     "summary": {"exercised": n, "total": n, "held": k, "text": f"{n}/{n} exercised, {k}/{n} held"},
     "result": "PASS" if k == n else "FAIL"}
json.dump(v, open(sys.argv[2], "w"), indent=2, allow_nan=False)
print("  verdict:", v["summary"]["text"], v["result"])
PYEOF
RESULT=PASS
echo "=== AEGIS-QNX E2E VERIFICATION PASSED (v1-full, $MODE) ==="
