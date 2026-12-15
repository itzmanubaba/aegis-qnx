# Narration of the live demo video

`media/aegis_qnx_v2_live_demo.mp4` is one unedited screen take of the live dashboard (QNX OS 8.0 guest, MuJoCo plant,
GPU policy). The voice-over was added afterwards with a local neural text-to-speech voice (Kokoro-82M, voice `af_heart`,
Apache-2.0), timed to the director log (`director_log.json` in the release). Nothing in the picture was edited.

| Time | Narration |
|---|---|
| 0:00 | This is AEGIS QNX: a deterministic safety shield between an AI and a medical robot, live on QNX OS 8. |
| 0:09 | The QNX target boots with its emergency stop latched, on purpose. Like a real collaborative robot, release takes two deliberate steps: reset, then enable. Only then does the shield hand authority to the AI. |
| 0:23 | In a simulated ICU bay, a seven-axis Kinova Gen 3 arm performs a bedside ultrasound exam on a breathing patient, with a nurse in the room. A neural network on a GPU drives the arm, and every single command passes through QNX, five hundred times a second, before it reaches a motor. |
| 0:43 | These overlays show exactly what the shield enforces: each joint's limits, a no-go zone around the patient's head, a safe force for the ultrasound probe, and speed limits whenever staff come close. On the right, live margins for all seven joints. |
| 1:00 | Now the AI goes rogue, commanding extreme torque. The control barrier function on QNX clamps every joint in real time. Zero limit violations. |
| 1:11 | Next, an adversarial attack on the policy's sensor inputs. The out-of-distribution score spikes, and the shield keeps the arm inside its envelope anyway. |
| 1:22 | Now the AI simply freezes. Within twenty-five milliseconds, the dead-man watchdog brings the arm to a safe stop. |
| 1:31 | Split screen: the very same AI, with and without the shield. On the left, unprotected, the arm drives into the patient at more than three hundred newtons, nine times the safe limit. On the right, protected by QNX, the probe stays gentle and every joint stays in bounds. |
| 1:53 | Now we kill the primary safety controller itself, with slay minus nine. A hot-standby shadow on another core, running the identical safety law in lockstep, takes over the arm instantly. Zero mismatches in over four million checks. |
| 2:07 | Next, a CPU storm floods the QNX guest. Because the shield runs at a higher real-time priority, it keeps its one-millisecond loop. |
| 2:19 | Emergency stop, through the native QNX resource manager at slash dev slash aegis. The latch holds the arm firmly in place, and the robot only comes back through the same deliberate two-step reset and enable, exactly as an operator would on the ward. |
| 2:36 | Every event is written to QNX's own s-log-2 black box. Here is the live process table, with each controller at its real-time priority, and the full audit trail streamed straight from the target, ready for a safety review. |
| 2:52 | AEGIS QNX: authenticated packets, a provable safety law, and N plus one failover on QNX. The AI can be smart. QNX keeps it safe. |
