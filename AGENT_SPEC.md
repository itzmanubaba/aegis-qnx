# AEGIS-QNX — Autonomous Agent Engineering Specification

## 1. Mission
Build a complete, rock-solid, visually unmistakable robotics safety & fault-tolerance system targeting **QNX OS 8.0 (x86_64 QEMU)** running on this Linux server, paired with a live **Linux-host physics plant (MuJoCo with RK4 fallback)** and a **real-time Web Dashboard** for recording a < 3-minute YouTube hackathon demo.

## 2. Architecture & Process Topology

```
+-------------------------------------------------------------------+
| Linux Server Host                                                 |
|  [AI Policy Generator + Fault Injector]                           |
|     - Normal smooth pick-and-place trajectory                     |
|     - Fault A: Inference Freeze (250 ms blackout)                 |
|     - Fault B: Rogue Torque Spike (+80 Nm into joint limit)       |
|     - Fault C: Split-screen Unprotected Baseline comparison       |
|                         | UDP :5555 (JointState + PolicyCmd)      |
|                         v                                         |
|  [Physics Plant: MuJoCo 2-DOF/6-DOF Arm or RK4 Fallback]          |
|                         ^ UDP :5555 reply (SafeTorque + Telemetry)|
|  [Web Telemetry Dashboard (FastAPI + WebSocket + Canvas)]         |
+-------------------------|-----------------------------------------+
                          | QEMU virtio-net hostfwd
+-------------------------v-----------------------------------------+
| QNX OS 8.0 x86_64 Guest (QEMU)                                    |
|  [aegis_resmgr] (Priority 40)                                     |
|     Mounts /dev/aegis/{status,cmd,estop}                          |
|     Handles open/read/write/devctl + slog2 black-box logs         |
|  [safety_supervisor - Primary] (Priority 60, SCHED_FIFO/SPORADIC) |
|     1 kHz timer_create + SIGEV_PULSE_INIT -> MsgReceivePulse()    |
|     Discrete-Time CBF Torque Clamp + Dead-Man Watchdog            |
|     Lock-free seqlock state mirror to /dev/shmem/aegis_state      |
|  [shadow_controller - N+1 Twin] (Priority 59)                     |
|     Monitors primary heartbeat with 5 ms failover trigger         |
|     On `slay -9 safety_supervisor`, binds UDP socket, runs full   |
|     CBF safety filter with zero bump, logs SLOG2_CRITICAL, and    |
|     optionally respawns clean primary via posix_spawn()           |
|  [chaos_hog] (Priority 10, SCHED_RR background attacker)          |
|     Saturates CPU cores to demonstrate QNX priority preemption    |
+-------------------------------------------------------------------+
```

## 3. Hard Technical Requirements & Invariants

1. **Zero APS Usage:** Adaptive Partitioning (APS) was removed in QNX 8.0. Do NOT reference `<sys/sched_aps.h>` or `SchedCtl(SCHED_APS_...)`. Use `SCHED_FIFO`, `SCHED_SPORADIC`, `ThreadCtl(_NTO_TCTL_RUNMASK, ...)`, and `PTHREAD_PRIO_INHERIT`.
2. **Genuine QNX 8.0 Native APIs (Must compile and run on QNX 8.0):**
   - `dispatch_create()`, `iofunc_func_init()`, `iofunc_attr_init()`, `resmgr_attach()`, `dispatch_context_alloc()`, `dispatch_block()`, `dispatch_handler()`
   - `ChannelCreate()`, `ConnectAttach()`, `MsgReceivePulse()`, `timer_create()`, `timer_settime()`, `SIGEV_PULSE_INIT()`
   - `shm_open("/aegis_state", ...)` + `mmap()` with sequence-lock for lock-free Primary->Shadow mirroring
   - `slog2_register()`, `slog2f()` verifiable via `slog2info`
   - `io-sock` UDP sockets (`-lsocket`)
3. **Mathematical Safety Guarantee (Control Barrier Function):**
   - Enforce joint angle bounds $q_i \in [q_{\min}, q_{\max}]$, velocity bounds $|\dot{q}_i| \le \dot{q}_{\max}$, and torque bounds $|\tau_i| \le \tau_{\max}$.
   - Extract the shared CBF filter into `qnx_target/src/cbf_filter.h` so BOTH `safety_supervisor` AND `shadow_controller` execute the exact same deterministic O(N) safety law during failover!
   - When AI policy packet age exceeds `WATCHDOG_NS` (25 ms), transition to `AEGIS_STATE_WATCHDOG` ($\tau = -K_d \dot{q}$).
   - When `/dev/aegis/estop` receives `"1"` or `"STOP"`, latch `AEGIS_STATE_ESTOP` until `"0"` or `"RESET"` is written.
4. **Zero-Bump N+1 Failover + Clean Respawn:**
   - Executing `slay -9 safety_supervisor` on the QNX guest MUST promote `shadow_controller` to `AEGIS_ROLE_SHADOW` immediately with zero joint-limit violations.
   - Upgrade `shadow_controller.c` to run full CBF control (not just damping) and optionally respawn `safety_supervisor` cleanly after a configurable holdover window (e.g., 3 seconds) or on `/dev/aegis/cmd` `"RESPAWN"`.
5. **QNX Non-Commercial License Guardrail:**
   - Do NOT publish comparative benchmark numbers (e.g., "QNX is X microseconds faster than Linux") in README, dashboard labels, or demo script. Frame all telemetry as **functional safety invariants** (SAFE / CBF_CLAMPED / WATCHDOG / FAILOVER / ESTOP, joint margin % remaining, zero violations, active controller role).

## 4. Implementation Milestones

- **Milestone 1 (QNX Target Build & Boot):** Verify `qnxsdp-env.sh`, boot QEMU via `scripts/bootstrap_qnx_qemu.sh`, compile all 4 QNX C binaries with `make -C qnx_target` cleanly with `-Wall -Wextra -Werror`.
- **Milestone 2 (Native Resource Manager + IPC):** Complete `/dev/aegis/{status,cmd,estop}` in `aegis_resmgr.c` with `PTHREAD_PRIO_INHERIT` mutex protection and clean JSON status output.
- **Milestone 3 (1 kHz CBF Supervisor + Shared-CBF Shadow Failover):** Extract `cbf_filter.h`, verify zero-allocation 1 kHz loop, implement full CBF + respawn in `shadow_controller.c`, and test `slay -9` live failover.
- **Milestone 4 (Physics Plant & Split-Screen Web Dashboard):** Upgrade `host_sim/plant_bridge.py` + `host_sim/dashboard_server.py` + `host_sim/static/index.html` into a unified live split-screen visualizer showing:
  - Left Canvas: **Unprotected AI Policy Arm** (slams into red joint limits on fault)
  - Right Canvas: **AEGIS-QNX Protected Arm** (smoothly clamps & stays inside safe envelope)
  - Live State Pill (`NOMINAL` / `CBF_CLAMPED` / `WATCHDOG` / `N+1 FAILOVER` / `ESTOP`), Active QNX Controller Badge (`PRIMARY` vs `SHADOW`), CBF margin bars, and live interactive buttons:
    1. Inject AI Rogue Torque Spike
    2. Inject AI Inference Freeze (250 ms)
    3. Launch On-Target `chaos_hog` CPU Storm
    4. Trigger Live `slay -9 safety_supervisor` (N+1 Failover)
    5. Toggle `/dev/aegis/estop`
- **Milestone 5 (E2E Verification + Codelab):** Ensure `scripts/verify_e2e.sh` passes end-to-end with assertions and finish `codelab/CODELAB.md` with exact reproducible commands and verified outputs.

## 5. 3-Minute Demo Video Storyboard
- `0:00–0:25`: The problem — AI robot policies stutter and spike; why monolithic OS loops fail. Show live QNX 8.0 QEMU boot + `uname -a` + `pidin`.
- `0:25–1:05`: Normal operation on split-screen dashboard + `cat /dev/aegis/status` proving native QNX Resource Manager & 1 kHz pulse loop.
- `1:05–1:45`: Fault injection — trigger AI Rogue Torque Spike + 250 ms Inference Freeze + `chaos_hog` CPU saturation. Unprotected arm crashes into red limit zone; AEGIS-QNX arm clamps smoothly and enters safe damping.
- `1:45–2:25`: The killer moment — run `slay -9 safety_supervisor` live in QNX terminal while the arm is moving. `shadow_controller` takes over with zero bump; `slog2info` prints failover audit trail; primary respawns cleanly.
- `2:25–2:50`: Architecture recap, native QNX 8.0 primitives checklist, and GitHub + Codelab URL.
