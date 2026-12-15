#!/usr/bin/env bash
# Manage the headless QNX OS 8.0 QEMU guest in a detached tmux session (integrator only).
#   ./scripts/qnx_vm.sh start     boot, wait for ssh, print uname -a
#   ./scripts/qnx_vm.sh status    is it up? (uname -a over ssh)
#   ./scripts/qnx_vm.sh console   attach to the serial console (detach: Ctrl-B D)
#   ./scripts/qnx_vm.sh stop      power off
#
# Hardening (SCRIPTS2-01, SCRIPTS3-01): tmux runs on a private socket (-L aegis-qnx) with
# exact-match targets (=name), so another session whose name shares a prefix is never touched;
# qemu.pid is trusted only if that pid really is qemu-system-x86_64 started with this VM's
# pidfile; every boot gets its own console log.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"
SESSION="${QNX_TMUX_SESSION:-aegis-qnx-vm}"
TMUX_SOCK="${QNX_TMUX_SOCKET:-aegis-qnx}"
PIDFILE="$QNX_VM_DIR/qemu.pid"
TM=(tmux -L "$TMUX_SOCK")

has_session() { "${TM[@]}" has-session -t "=$SESSION" 2>/dev/null; }

qemu_pid() {
  local p exe
  p="$(cat "$PIDFILE" 2>/dev/null)" || return 1
  [[ "$p" =~ ^[0-9]+$ ]] || return 1
  kill -0 "$p" 2>/dev/null || return 1
  exe="$(readlink "/proc/$p/exe" 2>/dev/null)" || return 1
  [[ "$exe" == */qemu-system-x86_64 ]] || return 1
  tr '\0' ' ' < "/proc/$p/cmdline" | grep -qF -- "$PIDFILE" || return 1
  echo "$p"
}

case "${1:-status}" in
  start)
    [[ -x "$QNX_VM_DIR/run_headless.sh" ]] || { echo "Run ./scripts/bootstrap_qnx_qemu.sh first"; exit 1; }
    if [[ -f "$PIDFILE" ]] && ! qemu_pid >/dev/null; then
      echo "[qnx_vm] removing stale pidfile $PIDFILE (pid $(cat "$PIDFILE" 2>/dev/null) is not this VM's QEMU)"
      rm -f "$PIDFILE"
    fi
    BOOT_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; BOOT_T0=$SECONDS; FRESH=0
    LOG="$QNX_VM_DIR/qemu-console-$(date -u +%Y%m%dT%H%M%SZ).log"
    if has_session || qemu_pid >/dev/null; then
      echo "[qnx_vm] already running (tmux -L $TMUX_SOCK session $SESSION, qemu pid $(qemu_pid || echo '?'))"
      LOG="$(ls -t "$QNX_VM_DIR"/qemu-console*.log 2>/dev/null | head -n 1 || true)"
    else
      printf -v run_cmd 'set -o pipefail; %q 2>&1 | tee -a %q' "$QNX_VM_DIR/run_headless.sh" "$LOG"
      "${TM[@]}" new-session -d -s "$SESSION" "bash -c $(printf '%q' "$run_cmd")"
      ln -sfn "$(basename "$LOG")" "$QNX_VM_DIR/qemu-console.log"
      FRESH=1
      echo "[qnx_vm] booting in tmux -L $TMUX_SOCK session '$SESSION' (console log: $LOG)"
    fi
    echo "[qnx_vm] waiting for ssh on $QNX_SSH_HOST:$QNX_SSH_PORT ..."
    end=$((SECONDS + ${QNX_BOOT_TIMEOUT:-240}))
    until qnx_ssh_probe "uname -a" 2>/dev/null; do
      if ! has_session && ! qemu_pid >/dev/null; then
        echo "[qnx_vm] ERROR: QEMU exited during boot. Console log tail:" >&2
        [[ -n "${LOG:-}" ]] && tail -n 15 "$LOG" | tr -d '\r' >&2
        exit 1
      fi
      if (( SECONDS >= end )); then
        echo "[qnx_vm] ERROR: no ssh after ${QNX_BOOT_TIMEOUT:-240}s (see ./scripts/qnx_vm.sh console)" >&2
        exit 1
      fi
      sleep 3
    done
    # Capture hook (DEMO1-07): a fresh boot leaves its console log plus a sidecar with the measured
    # time-to-ssh, so a demo boot beat can show the real log of a real boot (never a re-enacted one).
    if (( FRESH )); then
      printf '{"schema":"aegis.boot.v1","boot_started_utc":"%s","ssh_up_utc":"%s","seconds_to_ssh":%d,"console_log":"%s","uname":"%s"}\n' \
        "$BOOT_UTC" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" $((SECONDS - BOOT_T0)) "$(basename "$LOG")" \
        "$(qnx_ssh_probe 'uname -a' 2>/dev/null | tr -d '"\\\r\n' || true)" > "${LOG%.log}.boot.json"
      echo "[qnx_vm] up after $((SECONDS - BOOT_T0)) s; boot record ${LOG%.log}.boot.json"
    fi
    ;;
  status)
    if qnx_ssh_probe "uname -a" 2>/dev/null; then exit 0; fi
    echo "[qnx_vm] guest not reachable over ssh"; exit 1
    ;;
  console)
    exec "${TM[@]}" attach -t "=$SESSION"
    ;;
  stop)
    pid="$(qemu_pid || true)"
    qnx_ssh "shutdown" >/dev/null 2>&1 || true
    qnx_ssh_close
    "${TM[@]}" kill-session -t "=$SESSION" 2>/dev/null || true
    # Wait for QEMU to really exit: it holds a write lock on the disk image. Only the verified
    # QEMU pid is ever signalled; a vanished process is not an error.
    if [[ -n "$pid" ]]; then
      for sig in TERM KILL; do
        for _ in $(seq 1 20); do
          kill -0 "$pid" 2>/dev/null || break 2
          sleep 0.5
        done
        kill "-$sig" "$pid" 2>/dev/null || true
      done
    fi
    rm -f "$PIDFILE"
    echo "[qnx_vm] stopped"
    ;;
  -h|--help)
    sed -n '2,6p' "$0"
    ;;
  *)
    echo "usage: $0 {start|status|console|stop}" >&2; exit 2
    ;;
esac
