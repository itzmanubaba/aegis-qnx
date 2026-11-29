#!/usr/bin/env bash
# Manage the headless QNX OS 8.0 QEMU guest in a detached tmux session.
#   ./scripts/qnx_vm.sh start     boot, wait for ssh, print uname -a
#   ./scripts/qnx_vm.sh status    is it up? (uname -a over ssh)
#   ./scripts/qnx_vm.sh console   attach to the serial console (detach: Ctrl-B D)
#   ./scripts/qnx_vm.sh stop      power off
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"
SESSION="${QNX_TMUX_SESSION:-aegis-qnx-vm}"
LOG="$QNX_VM_DIR/qemu-console.log"
PIDFILE="$QNX_VM_DIR/qemu.pid"

qemu_pid() {
  local p
  p="$(cat "$PIDFILE" 2>/dev/null)" || return 1
  [[ -n "$p" ]] && kill -0 "$p" 2>/dev/null && echo "$p"
}

case "${1:-status}" in
  start)
    [[ -x "$QNX_VM_DIR/run_headless.sh" ]] || { echo "Run ./scripts/bootstrap_qnx_qemu.sh first"; exit 1; }
    if tmux has-session -t "$SESSION" 2>/dev/null || qemu_pid >/dev/null; then
      echo "[qnx_vm] already running (tmux session $SESSION, qemu pid $(qemu_pid || echo '?'))"
    else
      tmux new-session -d -s "$SESSION" "$QNX_VM_DIR/run_headless.sh 2>&1 | tee '$LOG'"
      echo "[qnx_vm] booting in tmux session '$SESSION' (console log: $LOG)"
    fi
    echo "[qnx_vm] waiting for ssh on $QNX_SSH_HOST:$QNX_SSH_PORT ..."
    t=0
    until qnx_ssh "uname -a" 2>/dev/null; do
      if ! tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "[qnx_vm] ERROR: QEMU exited during boot. Console log tail:" >&2
        tail -n 15 "$LOG" | tr -d '\r' >&2
        exit 1
      fi
      sleep 3; t=$((t + 3))
      if (( t >= ${QNX_BOOT_TIMEOUT:-240} )); then
        echo "[qnx_vm] ERROR: no ssh after ${t}s (see ./scripts/qnx_vm.sh console)" >&2
        exit 1
      fi
    done
    ;;
  status)
    if qnx_ssh "uname -a" 2>/dev/null; then exit 0; fi
    echo "[qnx_vm] guest not reachable over ssh"; exit 1
    ;;
  console)
    exec tmux attach -t "$SESSION"
    ;;
  stop)
    pid="$(qemu_pid || true)"
    qnx_ssh "shutdown" >/dev/null 2>&1 || true
    tmux kill-session -t "$SESSION" 2>/dev/null || true
    # Wait for QEMU to really exit: it holds a write lock on the disk image.
    for sig in TERM KILL ""; do
      for _ in $(seq 1 20); do
        [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null || break 2
        sleep 0.5
      done
      [[ -n "$sig" ]] && kill "-$sig" "$pid" 2>/dev/null
    done
    rm -f "$PIDFILE"
    echo "[qnx_vm] stopped"
    ;;
  *)
    echo "usage: $0 {start|status|console|stop}"; exit 2
    ;;
esac
