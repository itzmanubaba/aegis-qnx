#!/usr/bin/env bash
# Cross-compile the AEGIS-QNX binaries with QNX SDP 8.0 and start the safety stack on the
# QNX OS 8.0 QEMU guest. INTEGRATOR ONLY (it slays and restarts processes on the guest).
#
#   ./scripts/deploy_and_run.sh [--proto v2|v1] [--robot gen3|planar2] [--no-build] [--print-commands] [-h]
#   (--print-commands: print the guest start commands and exit without touching the guest)
#
# v2 (default; contract §4.9): keys k1-k4 pushed over ssh stdin (scripts/aegis_keys.sh push), then
#   aegis_resmgr2 -R <robot>                                     /dev/aegis/{status,estop,estop_reset,cmd,audit,params}
#   aegis_primary -R <robot> -k <keys> -p 5555 -b <bind> -c 0    prio 60, CPU0
#   aegis_shadow  -R <robot> -k <keys> -p 5555 -b <bind> -c 1    prio 59, CPU1 (respawns the standby)
#   A fresh v2 stack starts with ESTOP latched (source BOOT); arming it is a deliberate operator act.
# v1 (the shipped 2-DOF path):
#   aegis_resmgr -r -T <hang ms>; safety_supervisor -S -c 0x1 -L <ms>;
#   shadow_controller -c 0x2 -H 3000 -T <hang ms> -L <ms> -- <primary args>
#
# Env: AEGIS_PROTO, AEGIS_ROBOT, AEGIS_GUEST_BIND (v2 bind address; default 10.0.2.15, the QEMU
# user-net guest address the UDP forward delivers to), AEGIS_KEY_DIR, AEGIS_PRIMARY_ARGS /
# AEGIS_SHADOW_ARGS (v1 overrides, word-split on purpose), QNX_VM_CORES.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"

PROTO="${AEGIS_PROTO:-v2}"; ROBOT="${AEGIS_ROBOT:-gen3}"; BUILD=1; PRINT_ONLY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --proto) [[ $# -ge 2 ]] || { echo "ERROR: --proto needs a value" >&2; exit 2; }; PROTO="$2"; shift 2 ;;
    --robot) [[ $# -ge 2 ]] || { echo "ERROR: --robot needs a value" >&2; exit 2; }; ROBOT="$2"; shift 2 ;;
    --no-build) BUILD=0; shift ;;
    --print-commands) PRINT_ONLY=1; shift ;;
    -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "ERROR: unknown argument '$1' (see --help)" >&2; exit 2 ;;
  esac
done
[[ "$PROTO" =~ ^v[12]$ ]] || { echo "ERROR: --proto must be v1 or v2" >&2; exit 2; }
[[ "$ROBOT" =~ ^(gen3|planar2)$ ]] || { echo "ERROR: --robot must be gen3 or planar2" >&2; exit 2; }

D="$QNX_BIN_DIR"
printf -v QD '%q' "$D"
# qnx-core builds the v2 binaries into qnx_target/build/v2/x86_64 (resource manager: aegis_resmgr2) and the
# v1 binaries into qnx_target/build/x86_64 (integrator fix at the mega merge).
if [[ "$PROTO" == v2 ]]; then
  BUILD_DIR="$AEGIS_ROOT/qnx_target/build/v2/x86_64"
  BINS=(aegis_resmgr2 aegis_primary aegis_shadow chaos_hog)
  PROCS=(aegis_resmgr2 aegis_primary aegis_shadow)
else
  BUILD_DIR="$AEGIS_ROOT/qnx_target/build/x86_64"
  BINS=(aegis_resmgr safety_supervisor shadow_controller chaos_hog)
  PROCS=(aegis_resmgr safety_supervisor shadow_controller)
fi
ALL_PROCS='chaos_hog|aegis_shadow|aegis_primary|shadow_controller|safety_supervisor|aegis_resmgr2|aegis_resmgr'

# Each command line is built from %q-quoted words (SCRIPTS1-10); every process is started with all three
# streams redirected so the short-lived ssh shell can exit (never "cd ... && cmd &").
q() { local out="" w; for w in "$@"; do printf -v w '%q' "$w"; out+="$w "; done; printf '%s' "$out"; }
if [[ "$PROTO" == v2 ]]; then
  KD="$D/keys"; BIND="${AEGIS_GUEST_BIND:-10.0.2.15}"
  COMMON=(-R "$ROBOT" -k "$KD" -p 5555 -b "$BIND" -L "$AEGIS_LATENCY_MS")
  START_RESMGR="$(q "$D/aegis_resmgr2" -R "$ROBOT")"
  START_PRIMARY="$(q "$D/aegis_primary" "${COMMON[@]}" -c 0)"
  START_SHADOW="$(q "$D/aegis_shadow" "${COMMON[@]}" -c 1)"
  STACK_DESC="v2 stack (robot $ROBOT, bind $BIND, latency budget ${AEGIS_LATENCY_MS} ms)"
else
  # Overrides are deliberately word-split into separate arguments, then each word is quoted.
  # shellcheck disable=SC2206
  PRIMARY_ARGS=(${AEGIS_PRIMARY_ARGS:--S -c 0x1 -L $AEGIS_LATENCY_MS})
  if [[ "${QNX_VM_CORES:-2}" -ge 2 ]]; then SHADOW_MASK=0x2; else SHADOW_MASK=0x1; fi
  # The resmgr's NO ACTIVE CONTROLLER threshold and the shadow's hang fence are the same value (-T).
  SHADOW_ARGS="${AEGIS_SHADOW_ARGS:--c $SHADOW_MASK -H 3000 -T $AEGIS_HANG_MS -L $AEGIS_LATENCY_MS}"
  read -r -a SHADOW_ARR <<<"$SHADOW_ARGS"
  [[ "$AEGIS_HANG_MS" =~ ^[0-9]+$ ]] || { echo "ERROR: AEGIS_HANG_MS must be an integer" >&2; exit 2; }
  # shellcheck disable=SC2086 # validated integer (line above)
  START_RESMGR="$(q "$D"/aegis_resmgr -r -T $AEGIS_HANG_MS)"
  START_PRIMARY="$(q "$D/safety_supervisor" "${PRIMARY_ARGS[@]}")"
  START_SHADOW="$(q "$D/shadow_controller" "${SHADOW_ARR[@]}" -- "${PRIMARY_ARGS[@]}")"
  STACK_DESC="v1 stack (timing profile: $AEGIS_TIMING_PROFILE, CBF latency budget ${AEGIS_LATENCY_MS} ms, hang fence ${AEGIS_HANG_MS} ms)"
fi
if (( PRINT_ONLY )); then
  printf '%s\n' "$STACK_DESC" "$START_RESMGR" "$START_PRIMARY" "$START_SHADOW"
  exit 0
fi

if (( BUILD )); then
  echo "[1/5] Cross-compiling QNX 8.0 x86_64 binaries (qcc, -Werror)..."
  aegis_source_sdp
  # Rebuild only the QNX flavour (SCRIPTS3-05): 'make clean' would delete the Linux mock binaries
  # that a concurrent mock run is executing and respawning from.
  rm -rf "$AEGIS_ROOT/qnx_target/build/x86_64" "$AEGIS_ROOT/qnx_target/build/v2/x86_64"
  make -C "$AEGIS_ROOT/qnx_target" qnx
else
  echo "[1/5] --no-build: deploying the existing ${BUILD_DIR#"$AEGIS_ROOT"/} binaries"
fi
for b in "${BINS[@]}"; do
  [[ -f "$BUILD_DIR/$b" ]] || { echo "ERROR: ${BUILD_DIR#"$AEGIS_ROOT"/}/$b missing (protocol $PROTO)" >&2; exit 1; }
done
file "$BUILD_DIR"/* 2>/dev/null | sed 's/^/  /' || true

echo "[2/5] Stopping any previous stack on the guest..."
qnx_wait_ssh 30
qnx_ssh "mkdir -p $QD; true"
# slay only sends the signal: overwriting a binary whose process is still exiting fails with
# "Resource busy" (ETXTBSY). Wait (bounded) until none of the stack's processes is left.
# The primary and shadow respawn each other (N+1): killing them one after the other always leaves one alive to
# respawn the other. Freeze every stack process first (SIGSTOP), then kill them; repeat until none is left.
STACK_NAMES="chaos_hog aegis_shadow shadow_controller aegis_primary safety_supervisor aegis_resmgr2 aegis_resmgr"
gone=0
for _ in $(seq 1 50); do
  if ! qnx_ssh "pidin -F '%N' | grep -qE '$ALL_PROCS'"; then gone=1; break; fi
  qnx_ssh "for p in $STACK_NAMES; do slay -f -s STOP \$p >/dev/null 2>&1; done; for p in $STACK_NAMES; do slay -f -s KILL \$p >/dev/null 2>&1; done; true"
  sleep 0.2
done
(( gone )) || { echo "ERROR: previous AEGIS processes still present after 10 s:" >&2; qnx_ssh "pidin -F '%a %N' | grep -E '$ALL_PROCS'" >&2 || true; exit 1; }
# A fresh stack starts from a fresh state segment: v1 creates /aegis_state 0644 and v2 (rightly) refuses any
# segment that is not 0600 root, so a segment left by the other protocol would stop the stack from starting.
qnx_ssh "rm -f /dev/shmem/aegis_state"

if [[ "$PROTO" == v2 ]]; then
  echo "[3/5] Pushing keys k1-k4 (ssh stdin, 0600; never argv)..."
  "$AEGIS_ROOT/scripts/aegis_keys.sh" push "${AEGIS_KEY_DIR:-$HOME/.config/aegis-qnx/keys}"
else
  echo "[3/5] v1: no keys (CRC protocol)"
fi

echo "[4/5] Deploying to $QNX_SSH_USER@$QNX_SSH_HOST:$D ..."
for b in "${BINS[@]}"; do
  qnx_push "$BUILD_DIR/$b" "$D/$b"
  echo "  $b  sha256 $(sha256sum "$BUILD_DIR/$b" | cut -c1-16)"
done

echo "[5/5] Starting the $STACK_DESC..."
# Absolute paths: the shadow respawns "$(dirname argv[0])/<primary>".
qnx_ssh "cd $QD; \
  $START_RESMGR </dev/null >$QD/resmgr.log 2>&1 & \
  sleep 1; $START_PRIMARY </dev/null >$QD/primary.log 2>&1 & \
  sleep 1; $START_SHADOW </dev/null >$QD/shadow.log 2>&1 & \
  sleep 1; true"

# Every process must be up (SCRIPTS2-04); otherwise show why and fail.
ok=1
PIDIN="$(qnx_ssh "pidin -F '%a %N'")"
for p in "${PROCS[@]}"; do
  if grep -qE "(^|[ /])${p}[[:space:]]*\$" <<<"$PIDIN"; then echo "  running: $p"; else echo "  NOT RUNNING: $p" >&2; ok=0; fi
done
if (( ! ok )); then
  echo "--- guest logs (tail)" >&2
  qnx_ssh "for f in resmgr primary shadow; do echo \"== \$f.log\"; tail -n 20 $QD/\$f.log; done" >&2 || true
  exit 1
fi
echo "--- ls -l /dev/aegis"
qnx_ssh "ls -l /dev/aegis"
echo "--- pidin (AEGIS processes: priority + policy per thread)"
qnx_ssh "pidin | grep -E '$ALL_PROCS'" || true
echo "--- running argv"
for p in "${PROCS[@]}"; do qnx_ssh "pidin -p $p arg" || true; done
echo "--- cat /dev/aegis/status"
qnx_ssh "cat /dev/aegis/status"
if [[ "$PROTO" == v2 ]]; then
  echo "NOTE: a fresh v2 stack starts with ESTOP latched (source BOOT). Arm it deliberately:"
  echo "      echo RESET > /dev/aegis/estop_reset; echo ENABLE > /dev/aegis/estop_reset   (within 10 s)"
fi
