#!/usr/bin/env bash
# AEGIS v2 key management (contract §3.2). One 32-byte HMAC-SHA256 key per message type.
#
#   ./scripts/aegis_keys.sh gen [dir] [--force]   create plant/policy/cmd/estop/obs/policy_u .key
#                                                  (dir 0700, files 0600; default $AEGIS_KEY_DIR or
#                                                  ~/.config/aegis-qnx/keys); refuses to overwrite
#   ./scripts/aegis_keys.sh fp [dir]              print fingerprints (first 8 hex of sha256)
#   ./scripts/aegis_keys.sh check [dir]           verify presence, size 32 and 0600/0700 modes
#   ./scripts/aegis_keys.sh push [dir]            integrator only: write k1-k4 (plant, policy, cmd,
#                                                  estop) to $QNX_BIN_DIR/keys on the guest over ssh
#                                                  stdin (never argv). policy_u.key and obs.key never
#                                                  leave the host.
#
# Keys are never printed, never passed in argv and never stored in the repository (the lint
# fails on any tracked *.key). Only fingerprints are logged.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"

ALL_KEYS=(plant policy cmd estop obs policy_u)
QNX_KEYS=(plant policy cmd estop)
DEFAULT_DIR="${AEGIS_KEY_DIR:-$HOME/.config/aegis-qnx/keys}"

usage() { sed -n '2,15p' "$0"; }

key_dir_ok() {
  local d="$1" real
  real="$(realpath -m -- "$d")"
  if [[ "$real" == "$AEGIS_ROOT" || "$real" == "$AEGIS_ROOT"/* ]]; then
    echo "ERROR: key dir $d is inside the repository ($AEGIS_ROOT); keys never live in the repo" >&2
    return 1
  fi
}

fp_of() { sha256sum "$1" | cut -c1-8; }

mode_of() { stat -c '%a' "$1"; }

cmd_gen() {
  local d="$DEFAULT_DIR" force=0 a
  for a in "$@"; do
    case "$a" in
      --force) force=1 ;;
      -*) echo "ERROR: unknown option $a" >&2; exit 2 ;;
      *) d="$a" ;;
    esac
  done
  key_dir_ok "$d"
  umask 077
  mkdir -p -- "$d"; chmod 700 -- "$d"
  local k f tmp
  if (( ! force )); then
    for k in "${ALL_KEYS[@]}"; do
      [[ -e "$d/$k.key" ]] && { echo "ERROR: $d/$k.key exists (use --force to rotate all keys)" >&2; exit 1; }
    done
  fi
  for k in "${ALL_KEYS[@]}"; do
    f="$d/$k.key"; tmp="$(mktemp "$d/.$k.XXXXXX")"
    head -c 32 /dev/urandom > "$tmp"
    chmod 600 "$tmp"; mv -f "$tmp" "$f"
  done
  echo "[keys] generated ${#ALL_KEYS[@]} keys in $d"
  cmd_fp "$d"
}

cmd_check() {
  local d="${1:-$DEFAULT_DIR}" k f bad=0 sz
  [[ -d "$d" ]] || { echo "ERROR: key dir $d missing (run: make keys)" >&2; return 1; }
  [[ "$(mode_of "$d")" == 700 ]] || { echo "ERROR: $d mode $(mode_of "$d"), expected 700" >&2; bad=1; }
  for k in "${ALL_KEYS[@]}"; do
    f="$d/$k.key"
    if [[ ! -f "$f" ]]; then echo "ERROR: $f missing" >&2; bad=1; continue; fi
    sz="$(stat -c '%s' "$f")"
    [[ "$sz" == 32 ]] || { echo "ERROR: $f is $sz bytes, expected 32" >&2; bad=1; }
    [[ "$(mode_of "$f")" == 600 ]] || { echo "ERROR: $f mode $(mode_of "$f"), expected 600" >&2; bad=1; }
  done
  (( bad == 0 )) && echo "[keys] $d ok (${#ALL_KEYS[@]} keys, 32 bytes, 0600, dir 0700)"
  return "$bad"
}

cmd_fp() {
  local d="${1:-$DEFAULT_DIR}" k
  for k in "${ALL_KEYS[@]}"; do
    if [[ -f "$d/$k.key" ]]; then printf '  %-9s %s\n' "$k" "$(fp_of "$d/$k.key")"
    else printf '  %-9s (missing)\n' "$k"; fi
  done
}

cmd_push() {
  local d="${1:-$DEFAULT_DIR}" k rd q_rd q_new q_dst out
  cmd_check "$d"
  rd="$QNX_BIN_DIR/keys"
  printf -v q_rd '%q' "$rd"
  echo "[keys] pushing ${QNX_KEYS[*]} to $QNX_SSH_USER@$QNX_SSH_HOST:$rd (ssh stdin, 0600)"
  qnx_wait_ssh 30
  qnx_ssh "umask 077; mkdir -p $q_rd && chmod 700 $q_rd"
  for k in "${QNX_KEYS[@]}"; do
    printf -v q_new '%q' "$rd/$k.key.new"; printf -v q_dst '%q' "$rd/$k.key"
    qnx_ssh "umask 077; cat > $q_new && chmod 600 $q_new && mv -f $q_new $q_dst" < "$d/$k.key"
  done
  # Read back size + mode (never the bytes) so a short write or a loose mode fails here.
  out="$(qnx_ssh "ls -ln $q_rd")"
  for k in "${QNX_KEYS[@]}"; do
    grep -Eq "^-rw------- +[0-9]+ +[0-9]+ +[0-9]+ +32 .* $k\.key$" <<<"$out" ||
      { echo "ERROR: guest $rd/$k.key is not a 32-byte 0600 file:"; echo "$out"; exit 1; } >&2
  done
  if qnx_ssh "ls $q_rd" | grep -Eq 'policy_u\.key|obs\.key'; then
    echo "ERROR: policy_u.key/obs.key present on the guest; QNX must never hold them" >&2; exit 1
  fi
  echo "[keys] guest keys ok; fingerprints:"
  for k in "${QNX_KEYS[@]}"; do printf '  %-9s %s\n' "$k" "$(fp_of "$d/$k.key")"; done
}

case "${1:-}" in
  gen) shift; cmd_gen "$@" ;;
  fp) shift; [[ $# -le 1 ]] || { usage >&2; exit 2; }; cmd_fp "$@" ;;
  check) shift; [[ $# -le 1 ]] || { usage >&2; exit 2; }; cmd_check "$@" ;;
  push) shift; [[ $# -le 1 ]] || { usage >&2; exit 2; }; cmd_push "$@" ;;
  -h|--help) usage ;;
  *) usage >&2; exit 2 ;;
esac
