# Codelab: A Deterministic AI Safety Shield & N+1 Failover Supervisor on QNX OS 8.0

> **Track:** Best Codelab / Tutorial · **Time:** about 90 minutes (including the SDP download) · **Target:** QNX OS 8.0 (`x86_64` QEMU) on a Linux host

[![What you will build: the live AEGIS-QNX shield on QNX OS 8.0](../media/aegis_live_split.gif)](../media/aegis_qnx_v2_live_demo.mp4)

**▶ [Watch the 3-minute live demo of what you will build](../media/aegis_qnx_v2_live_demo.mp4)**

Every console excerpt in this codelab was captured on the development host or on the **QNX OS 8.0 guest**, and each is
labeled with its source. The full, unedited logs are in [`evidence/qnx/`](evidence/qnx/) (QNX target),
[`evidence/host/`](evidence/host/) (host build and tests) and [`evidence/mock/`](evidence/mock/) (Linux mock target).

## What you will build

A three-process safety stack on QNX OS 8.0 that sits between an untrusted AI robot policy and the motors of a 2-DOF arm:

1. **`aegis_resmgr`**: a native QNX **resource manager** that exposes `/dev/aegis/status`, `/dev/aegis/estop` and `/dev/aegis/cmd`.
2. **`safety_supervisor`**: a **1 kHz pulse-driven** control loop (`timer_create` + `SIGEV_PULSE_INIT` + `MsgReceivePulse`). It validates
   every packet (CRC32), runs a **latency-aware Control Barrier Function (CBF)** and a **25 ms dead-man watchdog**.
3. **`shadow_controller`**: an **N+1 hot standby** that re-computes the primary's output in lockstep, takes over when you
   `slay -9` the primary, and hands control back to a freshly `posix_spawn()`ed primary.

A Linux-side physics plant and a split-screen web dashboard let you hit the stack with rogue torques, inference freezes, CPU storms
and process kills, and watch the protected arm stay inside its limits while an unprotected twin crashes.

![Live N+1 failover on QNX OS 8.0](img/qnx_dashboard_n1_failover.png)

## What you will learn

- Installing QNX SDP 8.0 **headlessly** and building a QEMU target with `mkqnximage`
- Writing a QNX 8.0 resource manager (`dispatch_create`, `iofunc_*`, `resmgr_attach`), plus the two mistakes that break one
- Kernel timer pulses and `MsgReceivePulse()` as the heartbeat of a hard real-time loop
- Mixed-criticality scheduling **without APS**: QNX 8.0 removed Adaptive Partitioning. You will use `SCHED_SPORADIC`, `SCHED_FIFO`,
  `ThreadCtl(_NTO_TCTL_RUNMASK)` and `PTHREAD_PRIO_INHERIT` instead
- A lock-free seqlock in `/dev/shmem`, zero-allocation hot paths, and `slog2` audit trails
- Safe process failover: liveness, fencing, an exclusive "right to drive" lock, handover, and the real bugs that break naive versions
- Why a safety filter needs an explicit **latency budget**, and how to test one with a negative control
- Turning every bug into a deterministic check: project lint rules with self-tests, and a **TLA+ model** of the
  failover protocol that found a real handover bug

## Prerequisites

- A Linux x86_64 host (tested on Ubuntu 24.04). KVM is optional: everything here was verified under TCG emulation
- A free myQNX account with the QNX **non-commercial** license (request it at <https://qnx.com/getqnx>)
- Basic C and POSIX knowledge

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> NOMINAL: first CRC-valid plant packet
    NOMINAL --> CBF_CLAMPED: AI torque violates the barrier
    CBF_CLAMPED --> NOMINAL: command admissible again
    NOMINAL --> WATCHDOG: no fresh policy for 25 ms
    WATCHDOG --> NOMINAL: policy fresh again
    NOMINAL --> ESTOP: "1" written to /dev/aegis/estop
    ESTOP --> NOMINAL: "0" written to /dev/aegis/estop
    NOMINAL --> FAILOVER: slay -9 safety_supervisor (shadow drives)
    FAILOVER --> NOMINAL: respawned primary takes the port back
```

---

## Step 1: Get the code and the host tools

```bash
sudo apt-get update
sudo apt-get install -y gcc make qemu-system-x86 qemu-utils openssh-client tmux python3-venv
cd aegis-qnx
make setup          # host_sim/.venv with FastAPI, uvicorn, websockets, pytest, MuJoCo
make test           # C unit tests (gcc) + Python tests -- no QNX needed yet
```

Real output from the C part of `make test` (`make -C qnx_target host test`), re-run by the integrator on the merged tree, excerpted (full log: [`evidence/host/c_build_and_tests.txt`](evidence/host/c_build_and_tests.txt)):

```
[closed-loop] RK4 plant @500 Hz, 1-step command delay, random initial states
  rogue +80/+60 Nm               trials=300  violations=0  closest approach to hard limit = 0.0443 rad
  rogue -80/-60 Nm               trials=300  violations=0  closest approach to hard limit = 0.0443 rad
  random bang-bang 120 Nm        trials=300  violations=0  closest approach to hard limit = 0.0576 rad
  rogue + 12 ms failover hold    trials=300  violations=0  closest approach to hard limit = 0.0442 rad
  policy freeze -> watchdog      trials=300  violations=0  closest approach to hard limit = 0.0444 rad
  rogue + 6ms delay + hold@peak  trials=300  violations=0  closest approach to hard limit = 0.0456 rad
[latency] latency-aware, delay-robust barrier vs stale state + held commands (rogue torque)
  L=  5 ms | state  40 ms stale, holds <=  50 ms | violations=116166 (negative control)
  L=  5 ms | state  20 ms stale, holds <=   0 ms | violations=0      closest approach=0.0480 rad
  L= 30 ms | state  40 ms stale, holds <=   0 ms | violations=0      closest approach=0.0398 rad
  L= 60 ms | state  50 ms stale, holds <=  50 ms | violations=0      closest approach=0.0318 rad
  L= 80 ms | state  60 ms stale, holds <= 100 ms | violations=0      closest approach=0.0134 rad
  L= 80 ms | state  80 ms stale, holds <=   0 ms | violations=0      closest approach=0.0106 rad
60 checks passed, 0 failed
[seqlock] 2M concurrent reads vs. a free-running (worst-case) writer
[seqlock] 2M concurrent reads vs. a 100 kHz writer (100x the control rate)
47 checks passed, 0 failed
```

> **How can C written for QNX run under gcc on Linux?** `qnx_target/compat/aegis_os.h` includes the real QNX headers when
> `__QNXNTO__` is defined. Otherwise it pulls in a small **test-only** shim that maps `ChannelCreate` / `timer_create(SIGEV_PULSE)` /
> `MsgReceivePulse` onto a Linux `timerfd`. The shim exists only so the control logic can be unit-tested; every claim about
> QNX behaviour in this codelab comes from the QNX guest.

---

## Step 2: Install QNX SDP 8.0 without a GUI

This is the procedure used for this project on a headless server, following QNX's
[unattended installation guide](https://www.qnx.com/developers/docs/qsc/com.qnx.doc.qsc.inst_larg_org/topic/create_headless_installation_linux_macos.html).
Keep your credentials in environment variables (`MYQNX_USER`, `MYQNX_PASS`) and never paste them into commands or files.

**2a. Log in to myQNX** to get a session cookie. The QNX guide passes `--form password=...` on the command line; this
variant feeds the form fields to curl through stdin instead, so the password never shows up in `ps`:

```bash
mkdir -p ~/.qnx && umask 077
printf 'form-string = "userlogin=%s"\nform-string = "password=%s"\n' "$MYQNX_USER" "$MYQNX_PASS" \
  | curl -s -K - --cookie-jar ~/.qnx/myqnxcookies.auth -X POST https://www.qnx.com/account/login.html -o login.html
grep -c -i logout login.html          # >= 1 means you are logged in
```

**2b. Download QNX Software Center** (the Linux installer is listed on
`https://www.qnx.com/download/group.html?programid=29178`; this project used build 2.0.4) and check the MD5 published on its page:

```bash
curl -L --cookie ~/.qnx/myqnxcookies.auth \
  https://www.qnx.com/download/download/79441/qnx-setup-2.0.4-202501021438-linux.run -o qnx-setup-lin.run
md5sum qnx-setup-lin.run              # bca161a97ab3e14189cf8e7c8227fb7d (as published)
chmod a+x qnx-setup-lin.run
./qnx-setup-lin.run force-override disable-auto-start agree-to-license-terms ~/qnxinstall   # accepts the EULA
```

**2c. Activate the license, mirror the catalogue, install SDP 8.0** with the command-line tool:

```bash
cd ~/qnxinstall/qnxsoftwarecenter
./qnxsoftwarecenter_clt -syncLicenseKeys -listLicenseKeys -myqnx.user="$MYQNX_USER" -myqnx.password="$MYQNX_PASS"
./qnxsoftwarecenter_clt -mirror -myqnx.user="$MYQNX_USER" -myqnx.password="$MYQNX_PASS"
./qnxsoftwarecenter_clt -listQuery com.qnx.qnx800 -myqnx.user="$MYQNX_USER" -myqnx.password="$MYQNX_PASS"
./qnxsoftwarecenter_clt -installBaseline com.qnx.qnx800 -destination ~/qnx800 \
  -myqnx.user="$MYQNX_USER" -myqnx.password="$MYQNX_PASS"
```

Real output on the development host (the license key is masked):

```
[<license-key>] - Activated - QNX Software Development Platform 8.0 - Perpetual - Developer License - Non-Commercial Single-User License ...
com.qnx.qnx800=8.0.0.00141T202311271501L
```

`qnxsoftwarecenter_clt` only accepts the password as an argument, so run it on a machine you control. The SDP is about
4.7 GB. Check it:

```bash
source ~/qnx800/qnxsdp-env.sh
qcc -V                     # lists 12.2.0,gcc_ntox86_64 among the targets
which mkqnximage           # ~/qnx800/host/common/bin/mkqnximage
```

The project scripts find the SDP themselves (`$QNX_SDP_DIR`, `~/qnx800`, `~/qnx/qnx800`, `/opt/qnx800`, ...; see
[`scripts/qnx_env.sh`](../scripts/qnx_env.sh)).

---

## Step 3: Build and boot a headless QNX 8.0 QEMU target

```bash
./scripts/bootstrap_qnx_qemu.sh        # mkqnximage image + run_headless.sh + aegis_ports.env
./scripts/qnx_vm.sh start              # boots in a detached tmux session, waits for ssh
```

Real output: the last line of `qnx_vm.sh start` is the guest's `uname -a`, run over SSH:

```
QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
```

What the bootstrap does, and the lessons behind each line:

| Piece | Why |
|---|---|
| `mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/id_ed25519.pub --build` | Builds `output/ifs.bin` plus a disk image and bakes in your public key. The image uses DHCP by default, which suits QEMU user networking. |
| `-drive file=output/disk-qemu.vmdk,if=ide` and `-device virtio-rng-pci` | Copied from SDP 8.0's own `mkqnximage/qemu/runimage`. The x86_64 image expects the disk on **IDE**, and sshd wants an entropy source. |
| `-netdev user,hostfwd=tcp:127.0.0.1:2222-:22,hostfwd=udp:127.0.0.1:5555-:5555` | User-mode networking: no bridge, no root. Ports are configurable (`QNX_SSH_PORT`, `QNX_HOST_UDP_PORT`) and saved to `aegis_ports.env`, so several QEMU guests can coexist. |
| `-enable-kvm -cpu host`, or **`-accel tcg -cpu max,-avx2`** | Without KVM, QEMU emulates the CPU in software (TCG). We found that with TCG and `-cpu max`, OpenSSL's AVX2 code paths crash inside the guest: `sshd` dies at boot with `Memory fault (core dumped)`. Bisecting with `OPENSSL_ia32cap` showed that masking **only** AVX2 (CPUID.7.EBX bit 5) fixes it, so the TCG CPU model drops AVX2. |
| `-pidfile`, and `qnx_vm.sh stop` waits for the pid | QEMU holds a write lock on the disk image. Restarting before the old process exits fails with *Failed to get "write" lock*. |

<details><summary>How the sshd crash was diagnosed on the serial console (real output)</summary>

```
# /system/bin/sshd -f /system/etc/ssh/sshd_config -d -e -p 2299
debug1: sshd version OpenSSH_10.4, OpenSSL 3.0.22 25 Aug 2026
[1] + Memory fault         /system/bin/sshd -f /system/etc/ssh/sshd_config| (core dumped)
# OPENSSL_ia32cap=':0' ...           -> private host key #1: ssh-ed25519 ...  (works)
# OPENSSL_ia32cap='~0x0:~0x20' ...   -> Server listening on :: port 2299.     (only AVX2 masked: works)
```
</details>

---

## Step 4: One wire protocol, one latency-aware safety law

### The wire protocol ([`shared/protocol.h`](../shared/protocol.h))

Two packed, little-endian, **56-byte** packets, pinned by `_Static_assert` and mirrored by Python's
`PLANT_FMT = "<IHHQQ2f2f2fII"` / `CMD_FMT = "<IHHQQ2f2fIIII"`. `test_wire_formats_match_c_header` parses the C struct and fails
the build if they drift, and both languages pin the same CRC32 reference vector (`0xCDBDCF71`). `flags.POLICY_VALID` separates
**sensor freshness** from **policy freshness**: during an inference freeze the plant keeps streaming the arm's state but marks
the AI torque as stale, so the watchdog acts on the policy's age.

### The CBF ([`qnx_target/src/cbf_filter.h`](../qnx_target/src/cbf_filter.h))

Both controllers `#include` the same header, so a failover can never change the law. For each joint:

- distance to the keep-out line: `d = q_max − δ − q` (δ = 0.05 rad, mirrored for the lower limit)
- admissible velocity with **latency budget L**: the joint may travel unbraked for `L_c` and must still stop within `d`:
  `v ≤ −a_b·L_c + √((a_b·L_c)² + 2·a_b·d)`, capped by `k_p·d` and `dq_max`
- torque window from the plant model `τ = M·(v − dq)/T + b·dq + g·sin(Σq)`, then actuator saturation `|τ| ≤ τ_max`

**Delay robustness.** If feedback can be L old, a fast velocity loop oscillates. So the loop slows with the budget:
`T = max(t_h, 1.5·L)` and `k_p ← min(k_p, 1/(2T))`. The braking curve also absorbs the extra loop lag:
`L_c = L + 2·(T − t_h)`. At the default L = 5 ms nothing changes (T = 30 ms, k_p = 15).

**Why this exists.** The first QNX runs under TCG emulation exposed it. During a rogue-torque spike combined with a CPU storm,
emulator stalls delivered plant state tens of milliseconds late, and the protected arm overshot its limit by 0.017 rad. The
original law had only been verified for a few milliseconds of delay. The test suite now carries a **latency envelope** with a
negative control, which shows the test can detect the failure (real output above):

| Budget L | Verified for | Used by |
|---|---|---|
| 5 ms | ≤ 20 ms stale state | KVM / real hardware (`kvm` profile) |
| 30 ms | ≤ 40 ms stale state | |
| 60 ms | ≤ 50 ms stale state + ≤ 50 ms held commands | |
| 80 ms | ≤ 60 ms stale + ≤ 100 ms holds, or ≤ 80 ms stale | QEMU/TCG (`tcg` profile) |

Primary and shadow take the budget as `-L <ms>`. If they ever disagree, the shadow's lockstep cross-check reports mismatches.

---

## Step 5: Write and mount a native QNX resource manager

[`qnx_target/src/aegis_resmgr.c`](../qnx_target/src/aegis_resmgr.c) attaches three paths, each with its own `iofunc_attr_t`:

```c
/* Order matters: <sys/iofunc.h> must precede <sys/dispatch.h>, otherwise RESMGR_OCB_T
 * defaults to void * and ocb->attr / ocb->offset do not compile. */
#include <sys/iofunc.h>
#include <sys/dispatch.h>
...
iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs, _RESMGR_IO_NFUNCS, &io_funcs);
io_funcs.read = io_read_handler;
io_funcs.write = io_write_handler;
attach_node(dpp, &resmgr_attr, &connect_funcs, &io_funcs, NODE_STATUS, "/dev/aegis/status", 0444);
attach_node(dpp, &resmgr_attr, &connect_funcs, &io_funcs, NODE_ESTOP,  "/dev/aegis/estop",  0666);
attach_node(dpp, &resmgr_attr, &connect_funcs, &io_funcs, NODE_CMD,    "/dev/aegis/cmd",    0666);
```

> **Pitfall 1: header order.** The first real `qcc` build failed with `dereferencing 'void *' pointer` on every `ocb->attr`.
> `<sys/iofunc.h>` must come before `<sys/dispatch.h>`.
>
> **Pitfall 2: reply buffers.** The framework replies *after* your read handler returns, so `SETIOV` must point at a buffer that
> outlives the call (here, a static per-node buffer), never at a local array.

The write handler pulls the payload with `resmgr_msgget()`. It accepts `1`/`STOP` and `0`/`RESET` on `estop`, and `RESPAWN` /
`RESET_COUNTERS` on `cmd`. Every accepted action goes to `slog2` with the client pid. A prio-35 audit-monitor thread shares an
event ring with the dispatch thread under a **`PTHREAD_PRIO_INHERIT`** mutex.

Real output from the QNX guest ([`evidence/qnx/`](evidence/qnx/)):

```
# ls -l /dev/aegis
crw-rw-rw-  1 root root 0,   1 2026-11-29 19:31 cmd
crw-rw-rw-  1 root root 0,   1 2026-11-29 19:31 estop
cr--r--r--  1 root root 0,   1 2026-11-29 19:31 status
# echo 1 > /dev/aegis/estop; cat /dev/aegis/estop; echo 0 > /dev/aegis/estop; cat /dev/aegis/estop
1
0
# cat /dev/aegis/status          (after an E2E run; event list trimmed)
{"platform":"QNX OS 8.0","state":"WATCHDOG","state_code":3,"active_role":"PRIMARY","ticks":180704,"last_seq":7251,
 "estop":0,"q":[0.0162,-0.8889],"dq":[-1.5372,-0.3466],"tau_ai":[-0.832,-0.474],"tau_safe":[6.917,1.560],
 "cbf_margin":[2.0677,1.0561],"margin_pct":[96.2,54.2],"clamp_mask":0,"clamp_events":5,"clamp_ticks":6004,
 "watchdog_events":2,"estop_events":1,"failover_count":1,"crc_rejects":5,"limit_violations":0,
 "primary_pid":3608596,"primary_alive":true,"primary_heartbeat_fresh":true,"shadow_pid":970775,"shadow_alive":true,
 "shadow_active":false,"lockstep_checks":136895,"lockstep_mismatch":0,"respawn_count":6,"events":[...,
 {"id":88,"t_ms":209002,"code":40,"sev":"CRITICAL","msg":"ESTOP LATCHED via /dev/aegis/estop (client pid 3608598)"},...]}
```

(`WATCHDOG` is the right final state: the host plant had just stopped streaming, so the dead-man switch engaged.)

---

## Step 6: The 1 kHz pulse-driven CBF supervisor

From [`safety_supervisor.c`](../qnx_target/src/safety_supervisor.c):

```c
int chid = ChannelCreate(_NTO_CHF_PRIVATE);
int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
struct sigevent ev;
SIGEV_PULSE_INIT(&ev, coid, rt_cfg.priority, AEGIS_PULSE_TICK, 0);
timer_create(CLOCK_MONOTONIC, &ev, &timer_id);
its.it_value.tv_nsec = its.it_interval.tv_nsec = 1000000;     /* 1 ms */
timer_settime(timer_id, 0, &its, NULL);

/* ---------------- hot path: 1 kHz, zero allocation ---------------- */
for (;;) {
    MsgReceivePulse(chid, &pulse, sizeof(pulse), NULL);      /* blocks until the kernel's tick pulse */
    ...
    aegis_ctrl_step(&ctrl, now);    /* drain UDP -> CRC32 -> watchdog -> CBF -> seqlock -> reply */
}
```

**Scheduling on QNX 8.0: no APS, use what replaced it.** QNX 7.x's Adaptive Partitioning was removed in 8.0. AEGIS gets its
temporal isolation from `SCHED_SPORADIC` (prio 60, a 400 µs budget per 1 ms, dropping to prio 30), `SCHED_FIFO`, and runmasks
([`aegis_rt.h`](../qnx_target/src/aegis_rt.h)). Real `pidin` on the QNX guest: the suffix is the scheduling policy (`s`
sporadic, `f` FIFO), and the state shows each thread blocked exactly where it should be:

```
  946197   1 data/aegis/aegis_resmgr       10f RECEIVE        1
  946197   2 data/aegis/aegis_resmgr       35f NANOSLEEP
  970775   1 data/aegis/shadow_controller  59f RECEIVE        1
  970775   2 data/aegis/shadow_controller  20f REPLY          1
 3039252   1 data/aegis/safety_supervisor  60s RECEIVE        163853
```

Note the resmgr's dispatch thread at `10f`: it was started at 40, but QNX message passing floats a server thread to the
priority of the client it serves. The shadow's respawn worker sits in `REPLY`, i.e. blocked in `waitpid()` on the primary it spawned.

**Zero allocation, enforced.** No `malloc`, `free`, stdio or `posix_spawn` may appear after the `hot path` marker or inside
`aegis_ctrl_step()` / `cbf_filter.h`. `test_zero_allocation_in_1khz_loops` scans the code with comments and strings stripped.

---

## Step 7: Zero-bump N+1 failover

- **Seqlock mirror.** The port owner publishes a snapshot every tick ([`protocol.h`](../shared/protocol.h)). Readers retry while
  the sequence is odd or changed, and `test_dev` requires zero torn reads over 2 million reads against a free-running writer.
- **Lockstep.** In standby the shadow re-runs `aegis_cbf_filter()` on the primary's published inputs: `lockstep_mismatch` stayed
  **0** over more than 100,000 checks on QNX.
- **Detect, fence, take over.**

| Condition | Action |
|---|---|
| heartbeat stale > 5 ms **and** primary pid gone (`slay -9`) | promote immediately |
| heartbeat stale > hang fence (`-T`, default 50 ms) but pid alive | **fence** with `SIGKILL`, then promote |
| heartbeat late but below the hang fence | tolerate (scheduling jitter is not a failure) |

- **Respawn and handover.** The 1 kHz loop only posts a semaphore. A prio-20 worker `posix_spawn()`s a clean primary and
  `waitpid()`s on it. The new primary requests the port, the shadow releases :5555 and goes back to standby, and a handover
  that doesn't complete within the hang fence is fenced.

### Bugs that break naive failover (all hit while building this)

1. **Zombies look alive.** An unreaped dead process still answers `kill(pid, 0)`. Deployed processes are orphaned to `procnto`,
   and the respawn worker `waitpid()`s immediately.
2. **`posix_spawn()` inherits sockets.** The respawned primary inherited the shadow's bound socket and could never bind :5555.
   The fix is `FD_CLOEXEC`, plus the handover timeout as a safety net.
3. **`SO_REUSEADDR` defeats exclusivity.** It's deliberately not set, so the port is an OS-enforced "right to drive" lock. (It
   also stopped the Linux mock from colliding with a QEMU guest forwarding host :5555.)
4. **Duplicate controllers.** A second live, heart-beating instance refuses to start, and a superseded instance exits.
5. **`slay` exit status is a count.** On QNX, `slay` exits with the number of processes it signalled, so `1` means success.
6. **An equal-priority storm starves your shell.** `chaos_hog` runs at prio 10, the same as `sshd` and the console shell. On
   an emulated guest an unbounded storm made SSH unusable, which is exactly what priorities promise. Storms are now bounded
   (`chaos_hog 4 10 <seconds>`), and the escape hatch on the console is `on -p 30 slay -f chaos_hog`.
7. **Never hand control back to the process you fenced.** Found by the TLA+ model in Step 10, not by testing. The shadow
   `SIGKILL`s a stalled primary and promotes itself, but until the fenced process is reaped it still answers `kill(pid, 0)`,
   its last heartbeat can still look fresh, and its old `handover_req` is still set. The handover check accepted all three
   and released :5555 to a dying process, leaving the arm undriven until the handover timeout. The fix is one condition in
   [`shadow_controller.c`](../qnx_target/src/shadow_controller.c): `cur_ppid != fenced_pid`.

### Try it

```bash
ssh -p 2222 root@127.0.0.1
slay -9 safety_supervisor; echo "signalled: $?"
cat /dev/aegis/status                 # active_role: SHADOW, failover_count: 1
sleep 4; cat /dev/aegis/status        # active_role: PRIMARY again, new primary_pid
slog2info | grep aegis_
```

Real `slog2info` from the QNX guest during the run-5 E2E (timestamp and pid columns trimmed; full file:
[`evidence/qnx/slog2info.txt`](evidence/qnx/slog2info.txt)):

```
aegis_primary ctrl        1 safety_supervisor pid=3039252 online: 1 kHz pulse loop, CBF (latency budget 80 ms) + 25 ms watchdog, requesting handover from shadow, platform=QNX OS 8.0
aegis_primary ctrl      220 PRIMARY bound UDP :5555 and owns the plant (handover from shadow complete)
aegis_shadow  failover  200 PRIMARY LOST (pid=3039252 gone, heartbeat stale > 5 ms): N+1 shadow pid=970775 PROMOTED, failover #1, CBF law unchanged, q=(2.162,1.956)
aegis_shadow  failover  210 posix_spawn: clean safety_supervisor pid=3608596 (respawn #6)
aegis_shadow  failover  220 HANDOVER: control returned to clean primary pid=3608596 after holdover; shadow back to STANDBY
aegis_primary ctrl      220 PRIMARY bound UDP :5555 and owns the plant (handover from shadow complete)
```

`q=(2.162,1.956)`: the primary was killed while a +80 Nm rogue torque pinned the arm against its barrier. The shadow held it
there with zero violations.

---

## Step 8: The physics plant and the split-screen dashboard

```bash
make qnx-demo          # against the QNX guest (ports and timing profile come from aegis_ports.env)
make mock-demo         # against the Linux mock target
```

| Button | What happens |
|---|---|
| Inject Rogue Torque Spike | the AI outputs +80 / +60 Nm for 1.5 s on **both** arms |
| Inject AI Inference Freeze | 250 ms of stale policy output (`POLICY_VALID` cleared) |
| Toggle `chaos_hog` CPU Storm | `chaos_hog 4 10 20` over SSH (bounded to 20 s), or `slay -f chaos_hog` |
| Trigger `slay -9 safety_supervisor` | live N+1 failover, then respawn after the 3 s holdover |
| Toggle `/dev/aegis/estop` | `echo 1|0 > /dev/aegis/estop` |

![Rogue torque on QNX: the unprotected arm violates, the AEGIS arm clamps](img/qnx_dashboard_rogue_torque.png)

![Respawned primary back in control on QNX](img/qnx_dashboard_respawned.png)

---

## Step 9: End-to-end verification on QNX

```bash
# shipped v1 path (2-DOF arm, CRC protocol): the run shown below
./scripts/deploy_and_run.sh --proto v1                    # qcc cross-build (-Wall -Wextra -Werror), deploy, start
./scripts/verify_e2e.sh --target qnx --scenario v1-full   # exit 0 only if every invariant holds
# v2 (Kinova Gen3, ICU bay, HMAC protocol, SCHED_SPORADIC controllers) after the MEGA merge
./scripts/deploy_and_run.sh                               # v2 stack; ESTOP is latched at boot (source BOOT)
./scripts/verify_e2e.sh --target qnx --scenario bedside_efast --reset-boot-latch [--model gen3_efast_v1]
```

> **Status after the MEGA merge (2026-12-15).** `v1-full` passed 16/16 in 3 of 3 runs on the guest
> ([`3d90`](evidence/verify/20261215T171134Z_a81308a-dirty_3d90/), [`c44b`](evidence/verify/20261215T171150Z_a81308a-dirty_c44b/),
> [`b033`](evidence/verify/20261215T171206Z_a81308a-dirty_b033/)). The v2 `bedside_efast` runs **fail**: the protected
> arm held its limits in every run, but the Python plant does not keep real time, so the human-aware and watchdog
> rows do not hold. Every run, including the failures, is listed in
> [`docs/mega/reports/integrator.md`](../docs/mega/reports/integrator.md).

The scenario: 5 corrupted packets → rogue spike → **`slay -9 safety_supervisor` during the spike** → 3 s holdover and respawn →
250 ms freeze → ESTOP → `chaos_hog` storm with a second rogue spike.

Real output on the QNX OS 8.0 guest (run 6, current build; progress lines thinned; full log:
[`evidence/qnx/verify_e2e_full.txt`](evidence/qnx/verify_e2e_full.txt)):

```
[1] QNX OS version
  QNX noname 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
  [PASS] target runs QNX
  ...
  timing profile: tcg (CBF latency budget 80 ms, shadow hang fence 250 ms, drive timeout 100 ms)
[5] Physics scenario: CRC faults, rogue torque + slay -9 failover, respawn, freeze, estop, chaos_hog
  >> t= 3.00s slay: slay -9 safety_supervisor: 1 process(es) signalled
t=  4.00s state=FAILOVER    role=SHADOW  QNX q=(+2.15,+1.95) viol=0 | RAW q=(+2.65,+2.45) viol=1 margin%=(0,0)
t=  9.01s state=ESTOP       role=PRIMARY QNX q=(-0.02,+0.72) viol=0 | RAW q=(-0.25,+0.55) viol=0 margin%=(99,63)
  >> t=10.50s chaos: chaos_hog started: 4 threads SCHED_RR prio 10 for 2 s
t= 12.01s state=CBF_CLAMPED role=PRIMARY QNX q=(+2.07,+1.86) viol=0 | RAW q=(+2.65,+2.45) viol=1 margin%=(3,3)
=== AEGIS-QNX functional safety invariants ===
  [PASS] QNX-protected arm: zero joint-limit violations  (violation steps=0, closest approach to hard limit=0.0296 rad)
  [PASS] QNX (primary or shadow) always in control: drive fallback never used  (drive_fallback_ticks=0)
  [PASS] Unprotected baseline arm DID violate limits (fault is real)  (raw violation steps=2193, hard-stop crashes=14)
  [PASS] N+1 failover: SHADOW drove the arm after slay -9  (... failover transitions=1)
  [PASS] Clean respawn: PRIMARY back in control after holdover  (handbacks=1, final role=PRIMARY)
  [PASS] Respawned primary is a new process  (primary pid 7467030 -> 8228884)
  [PASS] Shadow lockstep cross-check: zero mismatches  (checks=11558, mismatches=0)
  [PASS] Corrupted packets rejected by CRC32 validation  (sent=5, target crc_rejects=5)
  ...
=== ALL INVARIANTS HOLD (14/14) ===
=== AEGIS-QNX E2E VERIFICATION PASSED (qnx) -- evidence in codelab/evidence/qnx ===
```

**Repeatability** ([`evidence/qnx/repeatability.txt`](evidence/qnx/repeatability.txt)): zero joint-limit violations in
every QNX run. On the original build, all 14 invariants held in 4 of 5 consecutive runs. In the other run, one emulator stall
exceeded the drive's 100 ms command timeout, the simulated drive braked locally for 4 ticks, and the arm stayed inside its
limits. The current build (fenced-handover fix, shared SSH channel) is listed separately in the same file. The latest
take (2026-12-15, KVM, production thresholds, fresh deploy) passed 14/14 in 5 of 5 consecutive runs; per-run consoles are
in [`evidence/qnx/repeatability_2026-12-15/`](evidence/qnx/repeatability_2026-12-15/). A second take the same day
(polish-r1, ~11:00 UTC) also passed 14/14 in 5 of 5 runs:
[`evidence/qnx/repeatability_2026-12-15_r2/summary.txt`](evidence/qnx/repeatability_2026-12-15_r2/summary.txt). A
third (polish-r2, ~11:30 UTC, deploy succeeded first time) passed 14/14 in 5 of 5 runs as well:
[`evidence/qnx/repeatability_2026-12-15_r3/summary.txt`](evidence/qnx/repeatability_2026-12-15_r3/summary.txt).

The Linux mock is less steady than the guest. In the polish-r2 take the first two `make check` attempts each failed one
mock check: the mock primary's heartbeat went stale for more than 50 ms, the shadow fenced it, and the plant braked
locally (6 and 61 ticks; the protected arm stayed inside its limits). The next two attempts and every targeted re-run
passed ([`flake_reruns.txt`](evidence/host/make_check_2026-12-15_r3/flake_reruns.txt)). The cause is not identified. If
you hit it, the slog shows `primary pid=... hung (heartbeat stale > 50 ms): fenced with SIGKILL`; re-run before
suspecting the code, and do not raise the thresholds to hide it.

If `deploy_and_run.sh` reports `sh: cannot create /data/aegis/...: Resource busy`, a process from the previous stack was
still exiting when its binary was overwritten. The script waits for `pidin` to show the old stack gone, and that
was not always enough (it failed again on 2026-12-15 with `pidin` already clean), so `qnx_push` now writes
`<binary>.new` and renames it over the old file.

### Timing profiles

`bootstrap_qnx_qemu.sh` records `AEGIS_TIMING_PROFILE` in `aegis_ports.env`, and every script reads it:

| Profile | When | CBF latency budget | Hang fence | Drive timeout |
|---|---|---|---|---|
| `kvm` | KVM or real hardware | 5 ms | 50 ms | 50 ms |
| `tcg` | QEMU software emulation (no `/dev/kvm`) | 80 ms | 250 ms | 100 ms |

Why a TCG profile exists: a 1 kHz pulse probe on the emulated guest showed occasional gaps of tens of milliseconds on both
vCPUs. A one-vCPU guest avoided them but saturated the single emulated core with the 1 kHz loops, starving `sshd`. Two vCPUs
with the `tcg` profile is the configuration verified above. The drive timeout is held at or below the 100 ms of command holds
that the 80 ms CBF budget is verified for.

## Step 10: Turn every bug into a check

A rule written in prose ("remember to include `iofunc.h` first") is forgotten by the next person or the next agent. Each
defect found while building AEGIS-QNX became a deterministic check, ordered from cheapest to most expensive:

| Layer | Tool | What it stops |
|---|---|---|
| Wire format and sync | [`test_protocol_sync.py`](../host_sim/tests/test_protocol_sync.py) | C/Python struct drift, allocation in the 1 kHz loops, APS APIs, benchmark claims |
| Project lint | [`scripts/aegis_lint.py`](../scripts/aegis_lint.py) | 8 rules, one per past defect (below), plus `shellcheck` |
| Feature map | [`FEATURE_MAP.md`](FEATURE_MAP.md) + [`test_feature_map.py`](../host_sim/tests/test_feature_map.py) | a dashboard control without a route, an invariant, or documentation |
| Protocol model | [`formal/AegisFailover.tla`](../formal/AegisFailover.tla) | split brain, handover to a fenced process, a permanently undriven arm |
| Runtime | `verify_e2e.sh` on QNX, `make demo-video` | anything the layers above can't see |

```bash
make lint      # self-test (every rule fires on a known-bad sample), then the repository
make formal    # TLC: the shipped protocol must pass; two negative controls must fail
make check     # everything CI runs (.github/workflows/ci.yml)
```

Each lint rule names the root cause in its message, so the fix is obvious from the error:

| Rule | Past defect it prevents |
|---|---|
| `include-order` | `<sys/dispatch.h>` before `<sys/iofunc.h>` breaks every `io_*` handler under `qcc` only |
| `exclusive-ctrl-port` | `SO_REUSEADDR` lets two controllers bind :5555; missing `FD_CLOEXEC` leaks it into `posix_spawn` |
| `no-pkill-exact` | `pkill -x safety_supervisor` never matches: Linux truncates `comm` to 15 characters |
| `tcg-cpu-model` | `-cpu max` without `-avx2` crashes `sshd` under TCG; a non-IDE disk doesn't boot the image |
| `no-excuse-comments` | `TODO`/`HACK`/"workaround" comments instead of a root-cause fix |
| `ctrl-port-literal` | `5555` hard-coded outside `protocol.h` / `aegis_proto.CTRL_PORT` |
| `remote-background-redirects` | `cmd &` over SSH without `</dev/null >log 2>&1` hangs `deploy_and_run.sh` |
| `shared-ssh-channel` | raw `ssh` calls: abandoned key exchanges pile up as pre-auth `sshd` children and starve the guest |

The TLA+ model has one action per loop iteration of `safety_supervisor.c` and `shadow_controller.c`. It covers `slay -9`,
hangs, emulator stalls, slow reaping of `SIGKILL`ed processes and failed respawns, with up to three faults per behaviour.
Real output:

```
$ make formal
PASS  shipped: all invariants and liveness properties hold (50686 distinct states found)
PASS  reuseaddr: TLC finds the expected counterexample (Invariant NoSplitBrain is violated)
PASS  prefix: TLC finds the expected counterexample (Invariant NeverHandOverToFenced is violated)
```

- **`shipped`** is model-checked (within the bounds in `formal/README.md`) for the following:
  - `NoSplitBrain`: at most one controller drives at any instant.
  - `DriverHoldsPort`: whoever drives holds the exclusive port.
  - `NeverHandOverToFenced`: control never goes back to a fenced process.
  - `AlwaysEventuallyDriven`: the arm is never left undriven for good.
  - `EventuallyPrimaryForGood`: once faults stop, a clean primary ends up in control.
- **`reuseaddr`** shows why bug 3 matters. With a non-exclusive bind, TLC finds a five-step trace in which the shadow and a
  dying primary drive at once.
- **`prefix`** is the pre-fix shadow from bug 7. It must fail, so the model is shown to catch the bug it found.

One timing assumption is explicit in the model: the shadow's respawn back-off (`RESPAWN_RETRY_NS`, 1 s) outlasts `SIGKILL`
delivery.

## Step 11: Record the demo

```bash
make demo-video     # live QNX guest -> demo/out/aegis_qnx_demo.webm + demo/out/demo_run.json
```

[`demo/record_demo.py`](../demo/record_demo.py) drives [`demo/director.html`](../demo/director.html): the live dashboard,
a terminal of real commands run on the QNX guest, and captions that follow the storyboard. Each beat waits for an observed
state (WATCHDOG seen, role `SHADOW`, role `PRIMARY` again) instead of a fixed delay. The take ends with a verdict in
`demo_run.json`, and the script exits non-zero if any functional-safety invariant failed. A take that shows a violation is
rejected rather than published. [`demo/NARRATION.md`](../demo/NARRATION.md) is the voice-over script, timed to the take.

The verdict uses `plant_bridge.check()`, the same invariant list `verify_e2e.sh` asserts, rather than a copy. The first
version of the recorder checked a hand-picked subset and passed a take with drive fallbacks. A sampler also timestamps every
drive-fallback tick, so a rejected take says *when* it failed. That is how the re-home bug below was found.

What happened on the TCG development host:

- **Every take passed the safety checks.** Zero joint-limit violations, zero lockstep mismatches, a clean `slay -9` failover
  and a clean respawn.
- **Every take was still rejected.** An emulator stall over 250 ms caused a hang fence plus a short drive fallback. The
  threshold stays where it is; record on KVM or hardware.
- **Bug found: re-homing rewound the link.** `Re-home both arms` reset the UDP sequence number to 0, so a reply still in
  flight with the old, higher number made every fresh reply look stale. The fix: the sequence number belongs to the link,
  not the simulation (`test_rehoming_never_rewinds_the_link_sequence` fails on the old code).

On a KVM host with the production thresholds ([`evidence/demo/demo_run.json`](evidence/demo/demo_run.json)), the third
of three takes passed all 12 checks. The first two were rejected: the recorder's Chromium and video encoder shared the
host's cores with QEMU and preempted its vCPU threads long enough to trip the 50 ms hang fence. Giving QEMU its own host
cores fixed it, with no change to the guest or any threshold. The README's *Demo take* section has the details.

### Capture every control headlessly, and render a native replay

Screenshots in a tutorial go stale. [`scripts/capture_dashboard.py`](../scripts/capture_dashboard.py) regenerates them
from a live run: it clicks every dashboard button with a real pointer click, waits until `/api/state` shows the state a
screenshot is named for (for example role `SHADOW` after `slay -9`, then a new primary pid reported alive by
`/dev/aegis/status`), and only then takes the screenshot. A sampler timestamps every drive-fallback tick, and the log of
what was observed goes to `capture_log.json` next to the PNGs.

```bash
host_sim/.venv/bin/python -m pip install -r host_sim/requirements-media.txt
host_sim/.venv/bin/python -m playwright install chromium
source scripts/qnx_env.sh
host_sim/.venv/bin/python host_sim/dashboard_server.py --target qnx --plant-port "$QNX_HOST_UDP_PORT" \
    --drive-timeout-ms "$AEGIS_DRIVE_TIMEOUT_MS" --port 8150 &
host_sim/.venv/bin/python scripts/capture_dashboard.py --base http://127.0.0.1:8150 --out codelab/img/mega
```

Result on the KVM guest, 2026-12-15 ([`img/mega/`](img/mega/), [`capture_log.json`](img/mega/capture_log.json)):
10 screenshots, protected arm 0 violation steps, 0 browser console errors, but `drive_fallback_ticks = 1`. In these
sessions `slay -9` is pressed while `chaos_hog` is running, and in every session whose metrics were read the plant's local
brake engaged briefly while the slay request was in flight (1, 20, 2 and 1 ticks of 2 ms). The verifier's scenario,
which slays before the storm, had none in 5/5 runs. Looking at the screenshots also found five UI defects (banner over
the arm at full reach, overlapping chart labels, stale chart history after re-homing, a clipped audit feed, cumulative
counters not labelled as such); all five are fixed in `host_sim/static/index.html`. The polish-r1 pass re-captured all
ten (fallback ticks 0, 1 and 0 across its three sessions; the committed set has 0) and fixed two more: the failover
tile lagged the banner by one status poll, and after re-homing the audit feed listed new entries above larger
timestamps from the previous run (it now draws a divider and dims the old run). The polish-r2 pass re-captured all
ten (fallback ticks 1, then 0 in the committed session) and fixed two more feed defects. Entries already in the target's
audit ring when the dashboard connected were stamped with this session's sim time (`0.02s`). They now read
`earlier`, are dimmed, and sit below a "dashboard connected" divider, and every event carries its re-home epoch. Also,
the `slay -9` operator line is stamped when the button is pressed, but under `chaos_hog` the SSH command took 5.8 s
to arrive, so the feed read like a 5.6 s failover. Actions slower than 1 s now log when they reached the target.

| | |
|---|---|
| ![rogue torque, CBF clamps](img/mega/02_rogue_torque_cbf_clamped.png) | ![slay -9, N+1 shadow drives](img/mega/05_slay9_n1_failover_shadow.png) |

To see the arms in 3D, record a run and replay it in MuJoCo:

```bash
host_sim/.venv/bin/python host_sim/render_native.py record --target qnx --scenario full \
    --port "$QNX_HOST_UDP_PORT" --drive-timeout-ms "$AEGIS_DRIVE_TIMEOUT_MS" --out codelab/evidence/render/live_full_run_r3
MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 host_sim/.venv/bin/python host_sim/render_native.py render \
    --run codelab/evidence/render/live_full_run_r3
```

`record` is `plant_bridge.run()` unchanged, with the same timeline and the same invariant list (14/14 in the recorded
run, [`result.json`](evidence/render/live_full_run_r3/result.json)), plus a 60 Hz sampler of both arms. `render` replays
those joint angles offscreen on GPU 1 and burns in the recorded QNX state, role and torques:
[`aegis_native_replay.mp4`](evidence/render/live_full_run_r3/aegis_native_replay.mp4). It's labelled REPLAY in every
frame, because it is one.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ERROR: QNX SDP 8.0 environment not found` | `source ~/qnx800/qnxsdp-env.sh`, or set `QNX_SDP_DIR` |
| `Memory fault (core dumped)` after `---> Starting sshd` under TCG | Use the generated `run_headless.sh` (`-cpu max,-avx2`) |
| `Could not set up host forwarding rule` | Another VM uses the port: `QNX_SSH_PORT=2223 QNX_HOST_UDP_PORT=5575 ./scripts/bootstrap_qnx_qemu.sh` |
| `Failed to get "write" lock` | The previous QEMU is still exiting: use `./scripts/qnx_vm.sh stop` (waits on the pidfile) |
| SSH `Connection timed out during banner exchange` | A storm at prio 10 is starving `sshd`. On the console: `on -p 30 slay -f chaos_hog` |
| SSH `Connection closed by 127.0.0.1` and many `sshd` in `pidin` | Abandoned key exchanges piled up. Kill the pre-auth `sshd` children on the console; the shipped `qnx_ssh` reuses one ControlMaster channel so this can't recur |
| `deploy_and_run.sh` never returns | Use the shipped script: each binary is backgrounded on its own (`cd x && cmd &` would keep the SSH channel open) |
| `refusing to start: safety_supervisor pid N is active` | Expected: only one live primary/shadow may exist |
| Verify step 3 sees `SHADOW` | The stack is mid-holdover after a failover; the verifier waits up to 15 s for `PRIMARY` |
| WATCHDOG trips without an injected freeze | Plant data arrived more than 25 ms late (emulator stall or busy host); the dead-man switch did its job |

## Appendix A: `slog2` / audit event codes

| Code | Event | Severity |
|---|---|---|
| 1 / 2 / 3 / 4 | start · scheduling applied · UDP :5555 bound · port busy | INFO / NOTICE / WARNING |
| 20 | CBF intervention episode | NOTICE |
| 30 / 31 | watchdog engaged / cleared | WARNING / NOTICE |
| 40 / 41 | ESTOP latched / released | CRITICAL / NOTICE |
| 50 | CRC32 / format reject | WARNING |
| 60 | joint-limit violation observed | ERROR |
| 70 | counters reset | NOTICE |
| 100 | operator command on `/dev/aegis/cmd` | NOTICE |
| 200 / 201 | N+1 failover (shadow promoted) / fence, superseded or handover timeout | CRITICAL |
| 210 / 211 | clean primary respawned / respawn failed | NOTICE / ERROR |
| 220 | handover back to the primary | NOTICE |
| 230 | lockstep mismatch | ERROR |
| 250 | no active controller | CRITICAL |

## Appendix B: Command-line reference

```
aegis_resmgr      [-r]                         -r: wipe /dev/shmem/aegis_state on start
safety_supervisor [-p prio] [-S] [-c mask] [-L ms]
                                               -S: SCHED_SPORADIC (400 us / 1 ms, low prio 30); -c: CPU runmask
                                               -L: CBF latency budget (default 5; must match the shadow)
shadow_controller [-p prio] [-c mask] [-H ms] [-T ms] [-L ms] [-P path] [-- primary args]
                                               -H: holdover before auto-respawn (0 = only on RESPAWN)
                                               -T: hang fence for a live primary (default 50)
chaos_hog         [threads] [prio] [seconds]   default 4 threads, SCHED_RR 10, until slain (seconds = 0)
plant_bridge.py   --target qnx|mock|none --scenario nominal|rogue|freeze|failover|full
                  [--port N] [--drive-timeout-ms N] [--backend mujoco|rk4] [--assert]
dashboard_server.py --target qnx|mock|none [--start-mock] [--plant-port N] [--drive-timeout-ms N] [--port 8080]
```
