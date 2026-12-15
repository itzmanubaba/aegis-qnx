#!/usr/bin/env bash
# Headless Linux bootstrapper for the QNX OS 8.0 x86_64 QEMU target.
# The QEMU command mirrors SDP 8.0's mkqnximage/qemu/runimage (IDE disk, virtio-net,
# virtio-rng) but uses user-mode networking + host port forwards instead of a bridge.
#   - locates QNX SDP 8.0 (qnxsdp-env.sh) and sources it
#   - builds a QEMU image with mkqnximage (root ssh key baked in)
#   - applies the QNX 8.0 sshd-auth buildfile fix
#   - writes run_headless.sh: user-mode networking with host port forwards
#       tcp 127.0.0.1:$QNX_SSH_PORT      (2222) -> guest :22   (ssh)
#       udp 127.0.0.1:$QNX_HOST_UDP_PORT (5555) -> guest :5555 (AEGIS control channel)
#   The chosen ports are saved to $QNX_VM_DIR/aegis_ports.env for all other scripts.
#
# Env: QNX_SDP_DIR, QNX_VM_DIR (~/qnxvm-x86_64), QNX_SSH_KEY, QNX_SSH_PORT (2222),
#      QNX_HOST_UDP_PORT (5555, host side of the UDP forward),
#      QNX_VM_MEM_MB (2048), QNX_VM_CORES (2), FORCE_REBUILD=1, MKQNXIMAGE_EXTRA="..."
set -euo pipefail
USER_SET_KEY="${QNX_SSH_KEY:-}"
source "$(dirname "${BASH_SOURCE[0]}")/qnx_env.sh"
# A fresh bootstrap gets a dedicated guest identity instead of creating (and baking in) the
# user's default ~/.ssh/id_ed25519 (SCRIPTS3-06).
if [[ -z "$USER_SET_KEY" && ! -f "${QNX_SSH_KEY}.pub" ]]; then
  QNX_SSH_KEY="$HOME/.ssh/aegis_qnx_ed25519"; export QNX_SSH_KEY
fi
VM_MARKER=".aegis-qnx-vm"

# rm -rf only on a directory this script created (SCRIPTS1-07, L-29).
safe_wipe_vm_dir() {
  local d="$1" real
  [[ -n "$d" ]] || { echo "ERROR: QNX_VM_DIR is empty" >&2; exit 1; }
  [[ -e "$d" ]] || return 0
  real="$(realpath -- "$d")"
  case "$real" in
    /|/home|/root|/tmp|/opt|/usr|/var|"$(realpath -- "$HOME")"|"$AEGIS_ROOT")
      echo "ERROR: refusing to wipe QNX_VM_DIR=$d (resolves to $real)" >&2; exit 1 ;;
  esac
  if [[ -n "$(ls -A -- "$real")" && ! -f "$real/$VM_MARKER" ]]; then
    echo "ERROR: $real is not empty and has no $VM_MARKER marker: not created by this script, refusing to wipe" >&2
    exit 1
  fi
  rm -rf -- "$real"
}

GUEST_UDP_PORT=5555                         # fixed in shared/protocol.h (AEGIS_UDP_CTRL_PORT)
MEM_MB="${QNX_VM_MEM_MB:-2048}"

echo "[1/6] Locating QNX SDP 8.0..."
aegis_source_sdp

for cmd in qcc mkqnximage qemu-system-x86_64 ssh-keygen; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: required command '$cmd' not found in PATH."
    echo "Hint: sudo apt-get install -y qemu-system-x86 openssh-client"
    exit 1
  fi
done
qcc -V 2>&1 | head -n 3 || true

echo "[2/6] Ensuring SSH key exists at $QNX_SSH_KEY..."
if [[ ! -f "${QNX_SSH_KEY}.pub" ]]; then
  mkdir -p "$(dirname "$QNX_SSH_KEY")"
  # Passphrase-less on purpose: unattended deploys. It is a dedicated key, used only for this guest.
  ssh-keygen -t ed25519 -N "" -C "aegis-qnx guest" -f "$QNX_SSH_KEY"
fi

echo "[3/6] Building QNX 8.0 QEMU image in $QNX_VM_DIR..."
if [[ -f "$QNX_VM_DIR/output/ifs.bin" && "${FORCE_REBUILD:-0}" != "1" ]]; then
  echo "  existing image found (set FORCE_REBUILD=1 to rebuild)"
else
  safe_wipe_vm_dir "$QNX_VM_DIR"
  mkdir -p "$QNX_VM_DIR"
  echo "created by aegis-qnx/scripts/bootstrap_qnx_qemu.sh" > "$QNX_VM_DIR/$VM_MARKER"
  pushd "$QNX_VM_DIR" >/dev/null
  # NOTE: pass an absolute key path; mkqnximage does not expand '~' after '='.
  # --usb=no: AEGIS uses no USB. With the default (yes) io-usb-otg runs and io-sock loads
  # -m usb, which on this QEMU machine retries "iousb0: IOUSB rw connect failed" about once
  # a second for the life of the guest: steady background work and slog2 noise.
  # shellcheck disable=SC2086
  mkqnximage --type=qemu --arch=x86_64 --usb=no --ssh-ident="${QNX_SSH_KEY}.pub" ${MKQNXIMAGE_EXTRA:-} --build

  echo "[4/6] Applying QNX 8.0 sshd-auth buildfile fix..."
  mkdir -p local/snippets
  printf "bin/sshd-auth=usr/libexec/sshd-auth\n" > local/snippets/system_files.custom
  printf "procmgr_symlink /system/bin/sshd-auth /usr/libexec/sshd-auth\n" > local/snippets/ifs_post.custom
  # shellcheck disable=SC2086
  if ! mkqnximage ${MKQNXIMAGE_EXTRA:-} --build; then
    echo "ERROR: rebuild with the sshd-auth fix failed; the image would boot without working ssh." >&2
    exit 1
  fi
  popd >/dev/null
fi
[[ -f "$QNX_VM_DIR/output/ifs.bin" ]] || { echo "ERROR: $QNX_VM_DIR/output/ifs.bin missing after build" >&2; exit 1; }
ls -l "$QNX_VM_DIR/output/" | sed 's/^/  /'

echo "[5/6] Writing $QNX_VM_DIR/run_headless.sh..."
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
  ACCEL="-enable-kvm -cpu host"
  PROFILE=kvm
  SMP_CORES="${QNX_VM_CORES:-2}"
  echo "  KVM available: hardware acceleration enabled"
else
  # -avx2: under QEMU TCG, OpenSSL's AVX2 code paths crash inside the QNX 8.0 guest
  # ("Memory fault" in sshd at boot). Verified by bisecting OPENSSL_ia32cap: masking
  # only CPUID.7.EBX[5] (AVX2) fixes it. KVM (-cpu host) is unaffected.
  ACCEL="-accel tcg -cpu max,-avx2"
  PROFILE=tcg
  # Two vCPUs under TCG as well. Measured trade-off on a host without nested KVM:
  #  - 2 vCPUs: occasional emulator stalls of tens of ms (hence the tcg timing profile)
  #  - 1 vCPU:  no such stalls, but the software-emulated core is saturated by the
  #             1 kHz control loops and sshd / the console starve (QNX priorities at work).
  SMP_CORES="${QNX_VM_CORES:-2}"
  echo "  /dev/kvm not accessible: using TCG software emulation, CPU model max without AVX2"
fi
DISK="$(ls "$QNX_VM_DIR"/output/disk-qemu.vmdk "$QNX_VM_DIR"/output/*.vmdk 2>/dev/null | head -n 1 || true)"
DRIVE_OPT=""
# Same disk attachment as SDP 8.0's own mkqnximage/qemu/runimage for x86_64: IDE.
# QEMU option values escape ',' as ',,'; the whole word is shell-quoted (SCRIPTS1-10).
if [[ -n "$DISK" ]]; then
  printf -v DRIVE_OPT -- '-drive %q' "file=${DISK//,/,,},if=ide,id=drv0"
fi
printf -v Q_VM_DIR '%q' "$QNX_VM_DIR"
printf -v Q_PIDFILE '%q' "$QNX_VM_DIR/qemu.pid"

cat > "$QNX_VM_DIR/run_headless.sh" <<EOF
#!/usr/bin/env bash
# Generated by aegis-qnx/scripts/bootstrap_qnx_qemu.sh
set -euo pipefail
cd $Q_VM_DIR
exec qemu-system-x86_64 \\
  $ACCEL \\
  -smp "$SMP_CORES" \\
  -m "$MEM_MB" \\
  -pidfile $Q_PIDFILE \\
  -nographic \\
  -serial mon:stdio \\
  -kernel output/ifs.bin \\
  $DRIVE_OPT \\
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \\
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:${QNX_SSH_PORT}-:22,hostfwd=udp:127.0.0.1:${QNX_HOST_UDP_PORT}-:${GUEST_UDP_PORT} \\
  -device virtio-net-pci,netdev=net0
EOF
chmod +x "$QNX_VM_DIR/run_headless.sh"
printf ': "${QNX_SSH_PORT:=%s}"\n: "${QNX_HOST_UDP_PORT:=%s}"\n: "${AEGIS_TIMING_PROFILE:=%s}"\n: "${QNX_VM_CORES:=%s}"\n' \
  "$QNX_SSH_PORT" "$QNX_HOST_UDP_PORT" "$PROFILE" "$SMP_CORES" \
  > "$QNX_VM_DIR/aegis_ports.env"
echo "  ports: ssh 127.0.0.1:$QNX_SSH_PORT, AEGIS UDP 127.0.0.1:$QNX_HOST_UDP_PORT -> guest :$GUEST_UDP_PORT"

# Fallback for images whose sshd is not started at boot (or fails on PAM): run this once
# on the guest serial console. It persists host keys + config under /data.
cat > "$QNX_VM_DIR/qnx_guest_start_ssh.sh" <<'EOF'
#!/bin/sh
mkdir -p /data/home/root/.ssh /data/var/run /data/etc/ssh
chmod 700 /data/home/root/.ssh
if [ ! -f /data/etc/ssh/ssh_host_ed25519_key ]; then
  ssh-keygen -t ed25519 -f /data/etc/ssh/ssh_host_ed25519_key -N ""
fi
cat > /data/etc/ssh/sshd_config <<'CFG'
Port 22
HostKey /data/etc/ssh/ssh_host_ed25519_key
PermitRootLogin prohibit-password
PubkeyAuthentication yes
AuthorizedKeysFile /data/home/root/.ssh/authorized_keys /root/.ssh/authorized_keys
PasswordAuthentication no
UsePAM no
PidFile /data/var/run/sshd.pid
CFG
slay -f sshd 2>/dev/null || true
/system/sbin/sshd -f /data/etc/ssh/sshd_config
echo "QNX sshd started on port 22 (host 127.0.0.1:2222)"
EOF
chmod +x "$QNX_VM_DIR/qnx_guest_start_ssh.sh"

echo "  pinning the guest host keys (StrictHostKeyChecking=yes everywhere)"
"$AEGIS_ROOT/scripts/aegis_known_hosts.sh" pin "$QNX_VM_DIR"

echo "[6/6] Done."
echo "  Boot (background tmux + log):  ./scripts/qnx_vm.sh start"
echo "  Boot (foreground console):     $QNX_VM_DIR/run_headless.sh     (Ctrl-A X to quit)"
echo "  SSH:                           ssh -i $QNX_SSH_KEY -p $QNX_SSH_PORT root@127.0.0.1"
