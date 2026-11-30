# AEGIS-QNX demo: voice-over script

These timestamps match the take produced by `make demo-video` (`demo/out/aegis_qnx_demo.webm`). Each line runs about
as long as its segment when read at a calm pace. The on-screen captions carry the same facts, so the video still makes
sense muted.

Guardrail: say nothing that compares operating-system performance. Describe what the system guarantees, not how fast it is.

| Time | On screen | Say |
| --- | --- | --- |
| 0:00 to 0:25 | `uname -a`, `pidin`: QNX OS 8.0, `safety_supervisor` at priority 60, `shadow_controller` at 59 | "AI robot policies are powerful, but they stall, they spike, and the process running them can die. AEGIS-QNX puts a small deterministic safety layer on QNX OS 8.0 between the AI and the motors. On the left, AI torque goes straight to the arm. On the right, it passes through AEGIS." |
| 0:25 to 1:05 | `/dev/aegis`, `cat /dev/aegis/status` twice: ticks and `lockstep_checks` rising, `lockstep_mismatch` 0 | "A kernel timer delivers a pulse every millisecond. The safety supervisor wakes in MsgReceivePulse and runs a control barrier function on every command. A native resource manager publishes the live state under /dev/aegis. A hot-standby shadow mirrors each tick through shared memory and re-computes the primary's output in lockstep: no mismatches." |
| 1:05 to 1:18 | Rogue torque spike: the left arm hits the red limit, the right arm shows `CBF_CLAMPED` | "Fault A: the policy commands eighty newton-metres into the joint limit. The unprotected arm crashes through. AEGIS clamps the torque exactly at the barrier, so the arm can always stop in time." |
| 1:18 to 1:28 | Inference freeze: `WATCHDOG` | "Fault B: the policy goes silent for a quarter of a second. The dead-man watchdog takes over and damps the arm to a safe stop." |
| 1:28 to 1:45 | `chaos_hog` CPU storm and a second rogue spike | "Fault C: a CPU storm saturates both cores at priority ten. The safety loop runs at priority sixty and preempts it every tick, and the second spike is still clamped." |
| 1:45 to 2:25 | `slay -9 safety_supervisor`; role switches to `SHADOW`, then back to `PRIMARY`; `slog2info` trail; `pidin` shows a new primary pid | "Now the real test. We kill the safety supervisor with slay minus nine while the arm is being pushed into its limit. The shadow is promoted at once, with the same safety law and the same state, and the arm never crosses its limit. After the holdover it posix_spawns a clean primary and hands control back. Every step is in QNX's own slog2 audit trail." |
| 2:25 to 2:50 | Recap card: QNX 8.0 primitives, GitHub, Codelab | "Resource manager, pulses, sporadic scheduling, priority inheritance, shared memory, posix_spawn and slog2. A failover protocol model-checked with TLA+, and zero joint-limit violations on the protected arm. The code and a step-by-step codelab are on GitHub." |
