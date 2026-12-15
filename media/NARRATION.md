# Narration of the live demo video

`media/aegis_qnx_v2_live_demo.mp4` is one unedited screen take of the live dashboard (QNX OS 8.0 guest, MuJoCo plant,
GPU policy). The voice-over was added afterwards with a local neural text-to-speech voice (Piper, `en_US-ryan-high`),
timed to the director log (`director_log.json` in the release). Nothing in the picture was edited.

| Time | Narration |
|---|---|
| 0:00 | This is AEGIS QNX: a deterministic safety shield for AI-driven medical robots, running live on QNX OS 8. |
| 0:09 | The QNX target boots with the emergency stop latched. We release it the way a real cobot requires: reset, then enable. |
| 0:24 | A seven-axis Kinova Gen 3, simulated in MuJoCo, performs a bedside ultrasound exam. Its neural policy runs on a GPU, and QNX checks every command, five hundred times a second. |
| 0:44 | The overlays show the envelopes the shield enforces: joint limits, the patient's head, and the staff zone. |
| 1:01 | Now the AI goes rogue, commanding extreme torque. The control barrier function on QNX clamps every joint. Zero limit violations. |
| 1:12 | Next, an adversarial attack on the policy's sensor inputs. Its out-of-distribution score spikes, and the shield keeps the arm inside its envelope. |
| 1:23 | Now inference freezes. Within twenty-five milliseconds, the dead-man watchdog brings the arm to a safe stop. |
| 1:32 | Split screen: the same AI, with and without the shield. Unprotected, the arm drives into the patient at over three hundred newtons. Protected by QNX, it stays safe. |
| 1:53 | Now we kill the primary safety controller itself, with slay minus nine. The N plus one shadow, running the identical law in lockstep, takes over the arm. Zero mismatches in over four million checks. |
| 2:08 | A CPU storm hits the QNX guest. The shield keeps running, at its priority. |
| 2:19 | Emergency stop, through the QNX resource manager at slash dev slash aegis. Latched, then released in two steps. |
| 2:37 | And every event is recorded in the QNX s-log-2 black box, with the process table live from the target. |
| 2:53 | AEGIS QNX. The AI can be smart. QNX keeps it safe. |
