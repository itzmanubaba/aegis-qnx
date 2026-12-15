"""SYNTHETIC TEST FIXTURE — not evidence. A verdict-shaped dict used only to exercise the caption,
narration, card and publish generators. Values are arbitrary; nothing here is a measured result."""
from aegisdemo import verdict as V


def synthetic_verdict(beats_played=("B0", "B1", "B2", "B3", "B4", "B5", "B6")) -> dict:
    gates = [V.gate("G-X", "synthetic gate", None, True, "m", 0, "== 0",
                    negative_control=V.NegativeControl("NC-X", {"raw": 7}, True))]
    t, beats = 0.0, []
    for b in ("B0", "B1", "B2", "B3", "B4", "B5", "B6"):
        beats.append({"id": b, "title": b, "status": "played" if b in beats_played else "dropped",
                      "t_start": t, "t_end": t + 18.0, "replay_after": b == "B3"})
        t += 18.0
    extra = {
        "kind": "demo_take", "storyboard": "v1-variantB", "target": "mock", "take_end_s": t + 2.0,
        "video_offset_s": 1.5, "card_beat": "B6", "git": {"sha7": "abcdef1", "dirty": False},
        "renderer": {"renderer": "SYNTHETIC GPU", "software": False},
        "facts": {"target_kind": "mock", "target_label": "LINUX MOCK TARGET — NOT QNX",
                  "physics_label": "SIMULATED ROBOT PHYSICS (mujoco, 2-DOF planar arm) on Linux host",
                  "policy_label": "SCRIPTED REFERENCE POLICY (hand-written)", "disclaimer": "Not certified.",
                  "target_phrase": "the Linux mock target (NOT QNX)", "platform": "linux-mock",
                  "redundancy": "N+1", "kill_verb": "pkill -9", "watchdog_ms": 25.0, "dt_s": 0.002},
        "measured": {
            "cold_open": {"raw_violation_s": 2.468, "protected_violation_steps": 0, "clamped_s": 3.114},
            "freeze": {"watchdog_s": 1.204, "raw_violation_s": 0.932, "protected_violation_steps": 0},
            "failover": {"failover_after_rogue_s": 2.117, "shadow_s": 3.402, "drive_fallback_delta": 0,
                         "failover_sim_t": 61.25},
            "attacks": {"corrupt_sent": 20, "crc_rejects_delta": 20, "estop_s": 3.01},
        },
        "scoreboard": {"unprotected_violation_steps": 4321, "protected_violation_steps": 0,
                       "unprotected_crashes": 3, "protected_min_limit_distance_rad": 0.0412,
                       "protected_cold_open_s": 0.0, "protected_freeze_s": 0.0},
        "beats": beats,
    }
    return V.build("20261215T000000Z_abcdef1_0000", gates, extra)
