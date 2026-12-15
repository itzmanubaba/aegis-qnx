"""Room layout of the simulated ICU bay (contract §1.2). World frame W: Z up, origin on the floor at the bay centre,
head of bed toward -X, robot side toward -Y. Every number here is either copied from contract §1.2 or is a scene
design choice (marked DV = design value). Units: metres, kilograms.
"""
from __future__ import annotations

import math

# Bay interior (contract): 5.0 x 4.5 x 2.8 m, walls at x = +-2.5, y = +-2.25.
ROOM_X = 2.5
ROOM_Y = 2.25
ROOM_H = 2.8
WALL_T = 0.12            # DV: wall thickness (drywall on steel studs ~ 0.12 m)

# Bed (contract): frame centre (0,0,0); mattress top z = 0.70; mattress 2.05 x 0.92; head end x = -1.02.
MATTRESS_LEN = 2.05
MATTRESS_WID = 0.92
MATTRESS_TOP = 0.70
MATTRESS_THK = 0.16      # DV
RAIL_ABOVE_MATTRESS = 0.28

# Robot cart (contract): top at (0.15, -0.66, 0.74), footprint 0.55 x 0.45. The cart body is centred 0.05 m further
# from the bed (y = -0.71, inside the +-0.10 m tolerance) so its top plate clears the mattress edge at y = -0.46.
ROBOT_MOUNT_POS = (0.15, -0.66, 0.74)
ROBOT_MOUNT_QUAT = (0.70710678, 0.0, 0.0, 0.70710678)   # yaw +90 deg, exact (+-0.005)
CART_CENTRE_XY = (0.15, -0.71)
CART_SIZE_XY = (0.55, 0.45)

IV_POLE_XY = (-0.70, 0.62)
IV_POLE_H = 2.0
IV_PUMP_Z = 1.2
MONITOR_POS = (-1.30, 0.70, 1.65)        # facing +X
VENTILATOR_XY = (-1.60, -0.75)
US_MACHINE_XY = (1.05, -1.10)
US_SCREEN_Z = 1.45
US_YAW_DEG = 65.0                         # DV: screen normal toward the bed side / foot
OVERHEAD_LIGHT_POS = (0.10, 0.0, 2.55)
DOOR_X = (1.6, 2.5)                       # opening in wall y = -2.25
DOOR_H = 2.2                              # DV
NURSE_DOOR_POS = (2.05, -2.0, 0.0)
WINDOW_Y = (-0.30, 1.50)                  # DV: opening in wall x = +2.5
WINDOW_Z = (0.90, 2.20)                   # DV

# Reach sphere the contract asks free objects to stay out of (centre robot_mount, radius 1.0 m).
REACH_KEEPOUT_R = 1.0

# Real masses (kg) of the scene objects. Sources: typical manufacturer catalogue ranges for each class of
# equipment, rounded; they are DESIGN VALUES for a simulated room, not measurements of a specific product.
MASSES_KG = {
    "scene_bed": 185.0,              # ICU bed incl. frame (catalogue range ~150-250 kg) DV
    "scene_mattress": 12.0,          # foam ICU mattress DV
    "scene_robot_cart": 62.0,        # steel pedestal cart sized to resist arm reaction loads DV
    "scene_gel_bottle": 0.28,        # contract
    "scene_iv_pole": 6.5,            # DV
    "scene_iv_pump": 2.4,            # large-volume infusion pump DV
    "scene_iv_bag": 1.05,            # 1 L bag DV
    "scene_monitor": 6.0,            # patient monitor DV
    "scene_monitor_arm": 4.0,        # DV
    "scene_ventilator": 48.0,        # ICU ventilator on trolley DV
    "scene_us_machine": 85.0,        # cart-based ultrasound system DV
    "scene_overhead_light": 18.0,    # exam light DV
    "scene_chair": 28.0,             # visitor recliner DV
    "scene_sink": 35.0,              # vanity + basin DV
    "scene_bin": 4.5,                # pedal bin DV
    "scene_sharps": 0.9,             # wall sharps container DV
    "scene_curtain_a": 3.2,          # privacy curtain DV
    "scene_curtain_b": 3.2,
    "scene_gas_panel": 22.0,         # headwall panel incl. regulators DV
    "scene_crash_cart": 70.0,        # loaded crash cart DV
    "scene_counter": 55.0,           # base + wall cabinets DV
    "scene_bedside_cabinet": 16.0,   # DV
    "scene_overbed_table": 11.0,     # DV
    "scene_window": 40.0,            # glazing + frame DV
    "scene_door": 45.0,              # sliding glass leaf DV
    "scene_clock": 0.6,              # DV
    "scene_sanitizer": 0.7,          # DV
}


# --------------------------------------------------------------------------------------------- sites (world frame)
def _yaw(deg):
    a = math.radians(deg) / 2
    return (math.cos(a), 0.0, 0.0, math.sin(a))


def _rot_xy(x, y, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return (c * x - s * y, s * x + c * y)


_MON_YAW = -12.0
_mdx, _mdy = _rot_xy(0.0065, 0.0, _MON_YAW)
_US_YAW = US_YAW_DEG
_udx, _udy = _rot_xy(-0.032, 0.0, _US_YAW)

SITE_POSES = {
    # contract-fixed names
    "robot_mount": (ROBOT_MOUNT_POS, ROBOT_MOUNT_QUAT),
    "iv_pump": ((IV_POLE_XY[0], IV_POLE_XY[1] - 0.14, IV_PUMP_Z), (1.0, 0.0, 0.0, 0.0)),
    "nurse_door": (NURSE_DOOR_POS, _yaw(90.0)),          # site +X points into the bay (+Y)
    # scene helper sites (prefix scene_site_)
    "scene_site_monitor_screen": ((MONITOR_POS[0] + _mdx, MONITOR_POS[1] + _mdy, MONITOR_POS[2] + 0.012),
                                  _yaw(_MON_YAW)),
    "scene_site_us_screen": ((US_MACHINE_XY[0] + _udx, US_MACHINE_XY[1] + _udy, US_SCREEN_Z), _yaw(_US_YAW)),
    "scene_site_window": ((ROOM_X, (WINDOW_Y[0] + WINDOW_Y[1]) / 2, (WINDOW_Z[0] + WINDOW_Z[1]) / 2), _yaw(180.0)),
    "scene_site_overhead_light": ((OVERHEAD_LIGHT_POS[0], OVERHEAD_LIGHT_POS[1], OVERHEAD_LIGHT_POS[2] - 0.02),
                                  (1.0, 0.0, 0.0, 0.0)),
    "scene_site_gel_bottle": ((CART_CENTRE_XY[0] + 0.17, CART_CENTRE_XY[1] - 0.12, ROBOT_MOUNT_POS[2] + 0.09),
                              (1.0, 0.0, 0.0, 0.0)),
}
EMPTY_SITES = ("robot_mount",)
