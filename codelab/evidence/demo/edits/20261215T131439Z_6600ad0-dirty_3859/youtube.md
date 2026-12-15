TITLE: AEGIS-QNX (LINUX MOCK REHEARSAL, not QNX): safety shield for untrusted robot AI

DESCRIPTION:
An untrusted controller drives a simulated robot arm. Every torque it asks for passes through AEGIS, a deterministic shield (control barrier function, dead-man watchdog, hot-standby shadow controller). On the left the same controller drives an unprotected twin.

What is real and what is simulated:
- LINUX MOCK TARGET — NOT QNX
- SIMULATED ROBOT PHYSICS (mujoco, 2-DOF planar arm) on Linux host
- SCRIPTED REFERENCE POLICY (hand-written)
- SYNTHETIC VOICE (offline text-to-speech)
- Recorded live · edited for length (prelude trimmed, one slowed-down replay of the same take, labelled)

Result of this take: 27/27 exercised, 27/27 held (PASS).
Run id: 20261215T131439Z_6600ad0-dirty_3859
Master take sha256: 0c511c8dc4e5ebbb8a725afcb2df7a4289ab8f6d280786bbe9fcb1389604e8be
Final cut sha256: dc3f1ed62483eb72c26dc555f8b054ed12bcbcc0da02099ef51cac1ef60d49ff

Chapters:
0:00 Cold open: same AI, with and without the shield
0:17 Architecture and live target state
0:35 Stuck inference: dead-man watchdog
0:53 Kill the safety controller under a rogue push
1:41 Replay of the failover (same take, slowed down)
1:53 Audit trail on the target
1:59 Corrupted traffic and E-STOP
2:19 Receipts: the take's verdict

Design vocabulary only. Not certified. Not a medical device.

Code and codelab: <repository URL — the human confirms the public URL before upload (L-34)>
