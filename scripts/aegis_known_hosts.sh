#!/usr/bin/env bash
# Pin the QNX guest's ssh host key in the repository (SCRIPTS1-04, L-29).
#
#   ./scripts/aegis_known_hosts.sh pin [vm_dir]   write scripts/qnx_known_hosts from the host keys
#                                                 mkqnximage generated (vm_dir/local/misc_files)
#   ./scripts/aegis_known_hosts.sh show           print the pinned entries with fingerprints
#
# mkqnximage generates the guest host keys on the build host and bakes them into the image, so
# the public halves can be pinned without connecting to the guest. Every AEGIS ssh then runs
# with StrictHostKeyChecking=yes against this file: a different key fails loudly.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"

case "${1:-}" in
  pin)
    vm="${2:-$QNX_VM_DIR}"
    shopt -s nullglob
    pubs=("$vm"/local/misc_files/ssh_host_*_key.pub)
    (( ${#pubs[@]} )) || { echo "ERROR: no ssh_host_*_key.pub under $vm/local/misc_files (bootstrap first)" >&2; exit 1; }
    tmp="$(mktemp "$QNX_KNOWN_HOSTS.XXXXXX")"
    trap 'rm -f "$tmp"' EXIT
    {
      echo "# QNX guest host keys, pinned from ${vm/#"$HOME"/\~}/local/misc_files by scripts/aegis_known_hosts.sh"
      for p in "${pubs[@]}"; do
        read -r typ key _ < "$p"
        [[ "$typ" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521))$ ]] || { echo "ERROR: bad key type in $p" >&2; exit 1; }
        printf '[%s]:%s %s %s\n' "$QNX_SSH_HOST" "$QNX_SSH_PORT" "$typ" "$key"
      done
    } > "$tmp"
    chmod 644 "$tmp"; mv -f "$tmp" "$QNX_KNOWN_HOSTS"; trap - EXIT
    echo "[known_hosts] pinned ${#pubs[@]} key(s) for [$QNX_SSH_HOST]:$QNX_SSH_PORT in ${QNX_KNOWN_HOSTS#"$AEGIS_ROOT"/}"
    ssh-keygen -l -f "$QNX_KNOWN_HOSTS"
    ;;
  show)
    aegis_check_known_hosts
    ssh-keygen -l -f "$QNX_KNOWN_HOSTS"
    ;;
  -h|--help) sed -n '2,10p' "$0" ;;
  *) echo "usage: $0 {pin [vm_dir]|show}" >&2; exit 2 ;;
esac
