#!/usr/bin/env bash
# Cross-compile the 4 AEGIS-QNX binaries with QNX SDP 8.0 and start the safety stack
# on the QNX OS 8.0 QEMU guest.
#
#   aegis_resmgr -r -T <hang ms>            /dev/aegis/{status,estop,cmd}, prio 40; NO ACTIVE
#                                           CONTROLLER uses the shadow's hang threshold
#   safety_supervisor -S -c 0x1             SCHED_SPORADIC prio 60, pinned to CPU0
#   shadow_controller -c 0x2 -H 3000 -- -S -c 0x1
#                                           prio 59 on CPU1, 3 s holdover, respawns the
#                                           primary with the same flags
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"

PRIMARY_ARGS="${AEGIS_PRIMARY_ARGS:--S -c 0x1 -L $AEGIS_LATENCY_MS}"
# Shadow on its own core when the target has 2+ CPUs; sharing CPU0 on a 1-vCPU guest.
if [[ "${QNX_VM_CORES:-2}" -ge 2 ]]; then SHADOW_MASK=0x2; else SHADOW_MASK=0x1; fi
SHADOW_ARGS="${AEGIS_SHADOW_ARGS:--c $SHADOW_MASK -H 3000 -T $AEGIS_HANG_MS -L $AEGIS_LATENCY_MS}"
BINS=(aegis_resmgr safety_supervisor shadow_controller chaos_hog)

echo "[1/4] Cross-compiling QNX 8.0 x86_64 binaries (qcc -Vgcc_ntox86_64, -Wall -Wextra -Werror)..."
aegis_source_sdp
make -C "$AEGIS_ROOT/qnx_target" clean qnx
file "$AEGIS_ROOT"/qnx_target/build/x86_64/* 2>/dev/null | sed 's/^/  /' || true

echo "[2/4] Stopping any previous stack on the guest..."
qnx_wait_ssh 30
qnx_ssh "mkdir -p $QNX_BIN_DIR; for p in chaos_hog shadow_controller safety_supervisor aegis_resmgr; do slay -f \$p >/dev/null 2>&1; done; true"
# slay only sends the signal: overwriting a binary whose process is still exiting fails with
# "Resource busy" (ETXTBSY). Wait until none of the stack's processes is left.
for _ in $(seq 1 50); do
  if ! qnx_ssh "pidin -F '%N' | grep -qE 'chaos_hog|shadow_controller|safety_supervisor|aegis_resmgr'"; then
    break
  fi
  sleep 0.2
done

echo "[3/4] Deploying to $QNX_SSH_USER@$QNX_SSH_HOST:$QNX_BIN_DIR ..."
for b in "${BINS[@]}"; do
  qnx_push "$AEGIS_ROOT/qnx_target/build/x86_64/$b" "$QNX_BIN_DIR/$b"
  echo "  $b"
done

echo "[4/4] Starting the QNX safety stack (timing profile: $AEGIS_TIMING_PROFILE, CBF latency budget ${AEGIS_LATENCY_MS} ms, hang fence ${AEGIS_HANG_MS} ms)..."
# Absolute paths: the shadow respawns "$(dirname argv[0])/safety_supervisor".
# Each process is orphaned from this short-lived shell and reaped by procnto.
D="$QNX_BIN_DIR"
# Background each binary on its own (never "cd ... && cmd &": that backgrounds a subshell
# whose stdout is still ssh's channel, so the ssh session would never end).
qnx_ssh "cd $D; \
  $D/aegis_resmgr -r -T $AEGIS_HANG_MS </dev/null >$D/resmgr.log 2>&1 & \
  sleep 1; $D/safety_supervisor $PRIMARY_ARGS </dev/null >$D/primary.log 2>&1 & \
  sleep 1; $D/shadow_controller $SHADOW_ARGS -- $PRIMARY_ARGS </dev/null >$D/shadow.log 2>&1 & \
  sleep 1; true"

echo "--- ls -l /dev/aegis"
qnx_ssh "ls -l /dev/aegis"
echo "--- pidin (AEGIS processes: priority + policy per thread)"
qnx_ssh "pidin | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'" || true
echo "--- cat /dev/aegis/status"
qnx_ssh "cat /dev/aegis/status"
