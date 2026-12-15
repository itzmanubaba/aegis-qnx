## AEGIS-QNX — Robotics & Medical

**What it does.** A small deterministic safety layer sits between an untrusted robot controller (an AI policy in the full design) and the motors. It filters every torque command with a latency-aware control barrier function, holds a dead-man watchdog, and keeps a hot-standby shadow controller that takes over if the primary is killed.

**What the video shows (one recorded take, edited for length).**
- Target: LINUX MOCK TARGET — NOT QNX (Linux mock target (QNX API shim, test only))
- SIMULATED ROBOT PHYSICS (mujoco, 2-DOF planar arm) on Linux host; SCRIPTED REFERENCE POLICY (hand-written)
- Verdict of the take: 27/27 exercised, 27/27 held → PASS
- Run 20261215T131439Z_6600ad0-dirty_3859

**How we kept it honest.** Every number in the captions, the voice-over and the receipts card is filled in from the take's verdict file; nothing is typed by hand (the dashboard itself shows live telemetry). A take is only used if every exercised gate held and every negative control showed its hazard. Rejected takes are kept.

_Design vocabulary only. Not certified. Not a medical device._
