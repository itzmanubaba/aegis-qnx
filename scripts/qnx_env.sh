#!/usr/bin/env bash
# Shared helpers for AEGIS-QNX scripts. Source it:  source "$(dirname "$0")/qnx_env.sh"
#
#   aegis_find_sdp      -> echoes the path of qnxsdp-env.sh (or returns 1)
#   aegis_source_sdp    -> sources it (exports QNX_HOST / QNX_TARGET / PATH)
#   qnx_ssh "cmd"       -> run a command on the QNX guest
#   qnx_push src dst    -> copy a file to the guest over ssh (no scp/sftp needed)
#   qnx_wait_ssh [secs] -> wait until the guest answers ssh

AEGIS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Ports chosen at bootstrap time (lets this VM coexist with other QEMU guests);
# explicit environment variables still take precedence.
if [[ -f "${QNX_VM_DIR:-$HOME/qnxvm-x86_64}/aegis_ports.env" ]]; then
  # shellcheck disable=SC1091
  source "${QNX_VM_DIR:-$HOME/qnxvm-x86_64}/aegis_ports.env"
fi
QNX_SSH_HOST="${QNX_SSH_HOST:-127.0.0.1}"
QNX_SSH_PORT="${QNX_SSH_PORT:-2222}"
QNX_HOST_UDP_PORT="${QNX_HOST_UDP_PORT:-5555}"   # host side of the forward to guest UDP 5555
# kvm (or real hardware): production thresholds. tcg: QEMU software emulation, whose vCPUs
# can freeze for tens of ms -> relaxed hang-fence / drive-timeout thresholds.
AEGIS_TIMING_PROFILE="${AEGIS_TIMING_PROFILE:-kvm}"
if [[ "$AEGIS_TIMING_PROFILE" == tcg ]]; then
  # Latency budget 80 ms: CBF verified (qnx_target/tests/test_cbf.c) for <= 60 ms stale
  # state + <= 100 ms held commands, so the drive timeout must stay <= 100 ms.
  AEGIS_HANG_MS="${AEGIS_HANG_MS:-250}"; AEGIS_DRIVE_TIMEOUT_MS="${AEGIS_DRIVE_TIMEOUT_MS:-100}"
  AEGIS_LATENCY_MS="${AEGIS_LATENCY_MS:-80}"
else
  AEGIS_HANG_MS="${AEGIS_HANG_MS:-50}"; AEGIS_DRIVE_TIMEOUT_MS="${AEGIS_DRIVE_TIMEOUT_MS:-50}"
  AEGIS_LATENCY_MS="${AEGIS_LATENCY_MS:-5}"
fi
QNX_SSH_USER="${QNX_SSH_USER:-root}"
QNX_SSH_KEY="${QNX_SSH_KEY:-$HOME/.ssh/id_ed25519}"
QNX_VM_DIR="${QNX_VM_DIR:-$HOME/qnxvm-x86_64}"
QNX_BIN_DIR="${QNX_BIN_DIR:-/data/aegis}"
export QNX_SSH_HOST QNX_SSH_PORT QNX_SSH_USER QNX_SSH_KEY QNX_VM_DIR QNX_BIN_DIR QNX_HOST_UDP_PORT
export AEGIS_TIMING_PROFILE AEGIS_HANG_MS AEGIS_DRIVE_TIMEOUT_MS AEGIS_LATENCY_MS

# One authenticated channel shared by every command (and by host_sim/target.py): each fresh
# key exchange is slow on an emulated guest, and abandoned handshakes pile up as pre-auth
# sshd children that starve the guest's sshd.
AEGIS_SSH_OPTS=(-i "$QNX_SSH_KEY" -p "$QNX_SSH_PORT"
  -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR
  -o ConnectTimeout=20 -o ServerAliveInterval=5
  -o ControlMaster=auto -o "ControlPath=$HOME/.ssh/aegis-cm-$QNX_SSH_PORT" -o ControlPersist=600)

aegis_find_sdp() {
  local c
  for c in "${QNX_SDP_DIR:+$QNX_SDP_DIR/qnxsdp-env.sh}" \
           "$HOME/qnx800/qnxsdp-env.sh" "$HOME/qnx/qnx800/qnxsdp-env.sh" \
           "/opt/qnx800/qnxsdp-env.sh" "/opt/qnx/qnx800/qnxsdp-env.sh"; do
    [[ -n "$c" && -f "$c" ]] && { echo "$c"; return 0; }
  done
  # Last resort: a bounded search of $HOME and /opt.
  c="$(find "$HOME" /opt -maxdepth 4 -name qnxsdp-env.sh 2>/dev/null | head -n 1)"
  [[ -n "$c" ]] && { echo "$c"; return 0; }
  return 1
}

aegis_source_sdp() {
  if [[ -n "${QNX_TARGET:-}" ]] && command -v qcc >/dev/null 2>&1; then
    return 0
  fi
  local env_sh
  if ! env_sh="$(aegis_find_sdp)"; then
    echo "ERROR: QNX SDP 8.0 not found (no qnxsdp-env.sh in \$QNX_SDP_DIR, ~/qnx800, /opt/qnx800)." >&2
    echo "       Install it with QNX Software Center (free non-commercial licence) or set QNX_SDP_DIR." >&2
    return 1
  fi
  # shellcheck disable=SC1090
  source "$env_sh"
  echo "[qnx_env] sourced $env_sh (QNX_TARGET=$QNX_TARGET)"
}

qnx_ssh() {
  ssh "${AEGIS_SSH_OPTS[@]}" "$QNX_SSH_USER@$QNX_SSH_HOST" "$@"
}

qnx_push() {
  local src="$1" dst="$2"
  # Write a sibling file and rename it over the target: a rename replaces the directory entry
  # even while an exiting process still maps the old binary, where an in-place overwrite fails
  # with "Resource busy" (ETXTBSY), as seen on a 2026-12-15 redeploy.
  qnx_ssh "cat > '$dst.new' && chmod 755 '$dst.new' && mv -f '$dst.new' '$dst'" < "$src"
}

qnx_wait_ssh() {
  local secs="${1:-180}" t=0
  until qnx_ssh "uname -a" >/dev/null 2>&1; do
    sleep 2; t=$((t + 2))
    if (( t >= secs )); then
      echo "ERROR: QNX guest did not answer ssh on $QNX_SSH_HOST:$QNX_SSH_PORT within ${secs}s" >&2
      return 1
    fi
  done
}

aegis_python() {
  if [[ -x "$AEGIS_ROOT/host_sim/.venv/bin/python" ]]; then
    echo "$AEGIS_ROOT/host_sim/.venv/bin/python"
  else
    echo python3
  fi
}
