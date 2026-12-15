#!/usr/bin/env bash
# Shared helpers for AEGIS-QNX scripts. Source it:  source "$(dirname "$0")/qnx_env.sh"
#
#   aegis_find_sdp      -> echoes the path of qnxsdp-env.sh (or returns 1)
#   aegis_source_sdp    -> sources it (exports QNX_HOST / QNX_TARGET / PATH)
#   qnx_ssh "cmd"       -> run a command on the QNX guest (bounded by AEGIS_SSH_CMD_TIMEOUT)
#   qnx_push src dst    -> copy a file to the guest over ssh stdin (no scp/sftp needed)
#   qnx_wait_ssh [secs] -> wait until the guest answers ssh (wall-clock deadline)
#   qnx_ssh_close       -> close the shared ControlMaster channel
#
# ssh policy (SCRIPTS1-04, SCRIPTS3-06, L-29): the guest host key is pinned in
# scripts/qnx_known_hosts (StrictHostKeyChecking=yes), only the configured identity is
# offered (IdentitiesOnly=yes), no password prompts (BatchMode=yes), and the ControlMaster
# socket is named by %C (hash of local host, remote host, port and user), so a changed
# target or user never reuses another target's root session.

AEGIS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QNX_VM_DIR="${QNX_VM_DIR:-$HOME/qnxvm-x86_64}"

# Ports chosen at bootstrap time (lets this VM coexist with other QEMU guests). The file is
# parsed as data, never sourced (SCRIPTS1-10): only allow-listed names with plain values are
# read, and explicit environment variables still take precedence.
aegis_load_ports_env() {
  local f="$1" line key val
  [[ -f "$f" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    if [[ "$line" =~ ^:\ \"\$\{([A-Z_]+):=([A-Za-z0-9._-]*)\}\"$ ]] ||
       [[ "$line" =~ ^([A-Z_]+)=([A-Za-z0-9._-]*)$ ]]; then
      key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
      case "$key" in
        QNX_SSH_PORT|QNX_HOST_UDP_PORT|AEGIS_TIMING_PROFILE|QNX_VM_CORES)
          [[ -z "${!key:-}" ]] && printf -v "$key" '%s' "$val" ;;
        *) echo "[qnx_env] WARNING: ignoring unknown key '$key' in $f" >&2 ;;
      esac
    elif [[ -n "$line" && "$line" != \#* ]]; then
      echo "[qnx_env] WARNING: ignoring unparsable line in $f: $line" >&2
    fi
  done < "$f"
}
aegis_load_ports_env "$QNX_VM_DIR/aegis_ports.env"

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
# Dedicated identity for the guest (SCRIPTS3-06). Images built before it existed carry the
# user's default ~/.ssh/id_ed25519.pub, which is used only if the dedicated key is absent.
if [[ -z "${QNX_SSH_KEY:-}" ]]; then
  if [[ -f "$HOME/.ssh/aegis_qnx_ed25519" ]]; then QNX_SSH_KEY="$HOME/.ssh/aegis_qnx_ed25519"
  else QNX_SSH_KEY="$HOME/.ssh/id_ed25519"; fi
fi
QNX_KNOWN_HOSTS="${QNX_KNOWN_HOSTS:-$AEGIS_ROOT/scripts/qnx_known_hosts}"
QNX_BIN_DIR="${QNX_BIN_DIR:-/data/aegis}"
AEGIS_SSH_CMD_TIMEOUT="${AEGIS_SSH_CMD_TIMEOUT:-60}"
export QNX_SSH_HOST QNX_SSH_PORT QNX_SSH_USER QNX_SSH_KEY QNX_VM_DIR QNX_BIN_DIR QNX_HOST_UDP_PORT
export QNX_KNOWN_HOSTS AEGIS_SSH_CMD_TIMEOUT
export AEGIS_TIMING_PROFILE AEGIS_HANG_MS AEGIS_DRIVE_TIMEOUT_MS AEGIS_LATENCY_MS

# One authenticated channel shared by every command (and by host_sim/target.py): each fresh
# key exchange is slow on an emulated guest, and abandoned handshakes pile up as pre-auth
# sshd children that starve the guest's sshd.
AEGIS_SSH_OPTS=(-i "$QNX_SSH_KEY" -p "$QNX_SSH_PORT"
  -o BatchMode=yes -o IdentitiesOnly=yes
  -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$QNX_KNOWN_HOSTS" -o LogLevel=ERROR
  -o ConnectTimeout=20 -o ServerAliveInterval=5 -o ServerAliveCountMax=3
  -o ControlMaster=auto -o "ControlPath=$HOME/.ssh/aegis-cm-%C" -o ControlPersist=600)

aegis_find_sdp() {
  # Fixed locations only (SCRIPTS2-07): a filesystem walk would pick an arbitrary copy.
  local c
  for c in "${QNX_SDP_DIR:+$QNX_SDP_DIR/qnxsdp-env.sh}" \
           "$HOME/qnx800/qnxsdp-env.sh" "$HOME/qnx/qnx800/qnxsdp-env.sh" \
           "/opt/qnx800/qnxsdp-env.sh" "/opt/qnx/qnx800/qnxsdp-env.sh"; do
    [[ -n "$c" && -f "$c" ]] && { echo "$c"; return 0; }
  done
  return 1
}

aegis_source_sdp() {
  if [[ -n "${QNX_TARGET:-}" ]] && command -v qcc >/dev/null 2>&1; then
    return 0
  fi
  local env_sh
  if ! env_sh="$(aegis_find_sdp)"; then
    echo "ERROR: QNX SDP 8.0 not found (no qnxsdp-env.sh in \$QNX_SDP_DIR, ~/qnx800, ~/qnx/qnx800, /opt/qnx800)." >&2
    echo "       Install it with QNX Software Center (free non-commercial licence) or set QNX_SDP_DIR." >&2
    return 1
  fi
  # shellcheck disable=SC1090
  source "$env_sh"
  echo "[qnx_env] sourced $env_sh (QNX_TARGET=$QNX_TARGET)"
}

aegis_check_known_hosts() {
  if [[ ! -s "$QNX_KNOWN_HOSTS" ]]; then
    echo "ERROR: pinned guest host key file $QNX_KNOWN_HOSTS is missing." >&2
    echo "       Run: ./scripts/aegis_known_hosts.sh pin   (reads the key mkqnximage generated)" >&2
    return 1
  fi
}

# Every remote command is bounded (SCRIPTS2-03): ServerAlive only detects a dead link, not a
# remote command blocked in a stuck resource manager.
qnx_ssh() {
  aegis_check_known_hosts || return 1
  timeout --kill-after=5 "$AEGIS_SSH_CMD_TIMEOUT" \
    ssh "${AEGIS_SSH_OPTS[@]}" "$QNX_SSH_USER@$QNX_SSH_HOST" "$@"
}

# Probe with a short connect timeout (used by the wait loops).
qnx_ssh_probe() {
  aegis_check_known_hosts || return 1
  timeout --kill-after=2 10 \
    ssh "${AEGIS_SSH_OPTS[@]}" -o ConnectTimeout=5 "$QNX_SSH_USER@$QNX_SSH_HOST" "$@"
}

qnx_ssh_close() {
  ssh "${AEGIS_SSH_OPTS[@]}" -O exit "$QNX_SSH_USER@$QNX_SSH_HOST" >/dev/null 2>&1 || true
}

qnx_push() {
  local src="$1" dst="$2" mode="${3:-755}" q_new q_dst
  # Write a sibling file and rename it over the target: a rename replaces the directory entry
  # even while an exiting process still maps the old binary, where an in-place overwrite fails
  # with "Resource busy" (ETXTBSY), as seen on a 2026-12-15 redeploy.
  # Paths are quoted with %q (SCRIPTS1-10), never interpolated inside single quotes.
  printf -v q_new '%q' "$dst.new"; printf -v q_dst '%q' "$dst"
  qnx_ssh "cat > $q_new && chmod $mode $q_new && mv -f $q_new $q_dst" < "$src"
}

qnx_wait_ssh() {
  # Deadline on the wall clock (SCRIPTS2-02): each probe can itself take seconds.
  local secs="${1:-180}" end=$((SECONDS + ${1:-180}))
  until qnx_ssh_probe "uname -a" >/dev/null 2>&1; do
    if (( SECONDS >= end )); then
      echo "ERROR: QNX guest did not answer ssh on $QNX_SSH_HOST:$QNX_SSH_PORT within ${secs}s" >&2
      return 1
    fi
    sleep 2
  done
}

aegis_python() {
  if [[ -x "$AEGIS_ROOT/host_sim/.venv/bin/python" ]]; then
    echo "$AEGIS_ROOT/host_sim/.venv/bin/python"
  else
    echo python3
  fi
}
