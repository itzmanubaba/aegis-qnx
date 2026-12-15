"""Builds the simulated ICU bay (contract §1.2, §5.2) into an existing ``mujoco.MjSpec``.

Design rules followed here:
- Every element name starts with ``scene_``, except the contract-fixed site names (``robot_mount``, ``iv_pump``,
  ``nurse_door``), the contract camera names (``cam_*``) and the two contract screen materials
  (``scene_monitor_screen``, ``scene_us_screen``).
- Scene bodies have no joints (nothing adds qpos/qvel/mocap to the model), so robot/human indices never shift.
- Physical geoms (group 0) collide with the robot and humans; decorative detail (group 1) has contype=conaffinity=0.
- Every body that represents a real object carries an explicit, realistic mass (``layout.MASSES_KG``, design values).
- Textures are project-authored procedural PNGs (``texgen.py``); no third-party asset is used.
"""
from __future__ import annotations

import math

import mujoco

from . import layout as L
from ._kit import Kit, axis_quat, bezier, look_at_quat, qmul, yaw_quat

LT = mujoco.mjtLightType
Q_UP = (1.0, 0.0, 0.0, 0.0)
Q_FACE_PX = axis_quat((0, 1, 0), 90)       # local +Z -> world +X
Q_FACE_NX = axis_quat((0, 1, 0), -90)      # local +Z -> world -X
Q_FACE_PY = axis_quat((1, 0, 0), -90)      # local +Z -> world +Y
Q_FACE_NY = axis_quat((1, 0, 0), 90)       # local +Z -> world -Y
Q_FACE_DN = axis_quat((1, 0, 0), 180)      # local +Z -> world -Z


def _quad_upright(face_quat, spin_deg=0.0):
    """Quad facing a horizontal direction with its texture upright (local +Y -> world +Z)."""
    return qmul(face_quat, axis_quat((0, 0, 1), spin_deg))


# ====================================================================================== materials
def materials(k: Kit) -> dict:
    M = {}
    M["floor"] = k.material("linoleum", tex="linoleum", texrepeat=(0.5, 0.5), texuniform=True, specular=0.35,
                            shininess=0.45, reflectance=0.10, roughness=0.55)
    M["wall"] = k.material("wall_paint", tex="wall_paint", texrepeat=(0.6, 0.6), texuniform=True, specular=0.08,
                           shininess=0.15, roughness=0.85)
    M["wall_accent"] = k.material("wall_accent", rgba=(0.70, 0.82, 0.83, 1), tex="wall_paint", texrepeat=(0.6, 0.6),
                                  texuniform=True, specular=0.08, shininess=0.15, roughness=0.85)
    M["ceiling"] = k.material("ceiling_tile", tex="ceiling_tile", texrepeat=(1 / 1.2, 1 / 1.2), texuniform=True,
                              specular=0.05, shininess=0.1, roughness=0.95)
    M["wood"] = k.material("wood", tex="wood", texrepeat=(1.2, 1.2), texuniform=True, specular=0.35,
                           shininess=0.5, reflectance=0.04, roughness=0.45)
    M["steel"] = k.material("steel", tex="steel", texrepeat=(2, 2), texuniform=True, specular=0.8, shininess=0.75,
                            reflectance=0.18, metallic=1.0, roughness=0.35)
    M["chrome"] = k.material("chrome", rgba=(0.82, 0.84, 0.86, 1), specular=1.0, shininess=0.95, reflectance=0.35,
                             metallic=1.0, roughness=0.12)
    M["alu"] = k.material("aluminium", rgba=(0.72, 0.74, 0.76, 1), specular=0.6, shininess=0.6, reflectance=0.1,
                          metallic=1.0, roughness=0.4)
    M["plastic"] = k.material("plastic_white", tex="plastic", texrepeat=(3, 3), texuniform=True, specular=0.3,
                              shininess=0.45, roughness=0.5)
    M["plastic_grey"] = k.material("plastic_grey", rgba=(0.55, 0.57, 0.60, 1), specular=0.3, shininess=0.4,
                                   roughness=0.55)
    M["plastic_dark"] = k.material("plastic_dark", rgba=(0.20, 0.21, 0.23, 1), specular=0.35, shininess=0.5,
                                   roughness=0.45)
    M["rubber"] = k.material("rubber", tex="rubber", texrepeat=(4, 4), texuniform=True, specular=0.1,
                             shininess=0.1, roughness=0.9)
    M["vinyl"] = k.material("mattress_vinyl", tex="vinyl", texrepeat=(3, 3), texuniform=True, specular=0.4,
                            shininess=0.55, reflectance=0.03, roughness=0.4)
    M["sheet"] = k.material("bed_sheet", rgba=(0.82, 0.84, 0.86, 1), specular=0.05, shininess=0.05, roughness=0.95)
    M["blanket"] = k.material("blanket", tex="blanket", texrepeat=(2.5, 2.5), texuniform=True, specular=0.03,
                              shininess=0.05, roughness=0.98)
    M["pillow"] = k.material("pillow", rgba=(0.95, 0.96, 0.97, 1), specular=0.05, shininess=0.05, roughness=0.95)
    M["curtain"] = k.material("curtain", tex="curtain", texrepeat=(2, 2), texuniform=True, specular=0.05,
                              shininess=0.05, roughness=0.95)
    M["glass"] = k.material("glass", rgba=(0.72, 0.84, 0.90, 0.16), specular=1.0, shininess=1.0, reflectance=0.2,
                            roughness=0.05)
    M["fluid"] = k.material("iv_fluid", rgba=(0.86, 0.93, 0.97, 0.45), specular=0.9, shininess=0.9, roughness=0.1)
    M["bag"] = k.material("iv_bag", rgba=(0.92, 0.95, 0.97, 0.35), specular=0.8, shininess=0.8, roughness=0.15)
    M["tube"] = k.material("tubing", rgba=(0.90, 0.95, 0.97, 0.55), specular=0.6, shininess=0.7, roughness=0.2)
    M["hose_blue"] = k.material("hose_blue", rgba=(0.42, 0.62, 0.86, 0.9), specular=0.4, shininess=0.5,
                                roughness=0.4)
    M["hose_clear"] = k.material("hose_clear", rgba=(0.88, 0.92, 0.95, 0.6), specular=0.6, shininess=0.6,
                                 roughness=0.25)
    M["night"] = k.material("night_city", tex="night_city", specular=0.0, shininess=0.0, emission=1.0,
                            roughness=1.0)
    M["clock"] = k.material("clock_face", tex="clock_face", specular=0.4, shininess=0.6, emission=0.05)
    M["guard"] = k.material("wall_guard", tex="wall_guard", texrepeat=(2, 2), texuniform=True, specular=0.25,
                            shininess=0.3, roughness=0.6)
    M["bezel"] = k.material("bezel_black", rgba=(0.06, 0.065, 0.07, 1), specular=0.7, shininess=0.8,
                            reflectance=0.05, roughness=0.2)
    M["monitor_screen"] = k.material("scene_monitor_screen", tex="monitor_screen", emission=0.9, specular=0.6,
                                     shininess=0.9, roughness=0.1, exact_name=True)
    M["us_screen"] = k.material("scene_us_screen", tex="us_screen", emission=0.9, specular=0.6, shininess=0.9,
                                roughness=0.1, exact_name=True)
    M["vent_screen"] = k.material("vent_screen", rgba=(0.10, 0.22, 0.30, 1), emission=0.55, specular=0.6,
                                  shininess=0.9, roughness=0.1)
    M["pump_screen"] = k.material("pump_screen", rgba=(0.20, 0.45, 0.35, 1), emission=0.7, specular=0.6,
                                  shininess=0.9, roughness=0.1)
    M["led_green"] = k.material("led_green", rgba=(0.2, 1.0, 0.35, 1), emission=1.0)
    M["led_amber"] = k.material("led_amber", rgba=(1.0, 0.7, 0.15, 1), emission=1.0)
    M["led_blue"] = k.material("led_blue", rgba=(0.3, 0.6, 1.0, 1), emission=1.0)
    M["lamp"] = k.material("lamp_emitter", rgba=(1.0, 0.97, 0.90, 1), emission=1.0, specular=0.0)
    M["troffer"] = k.material("troffer_dimmed", rgba=(0.80, 0.84, 0.86, 1), emission=0.25, specular=0.2)
    M["red"] = k.material("crash_cart_red", rgba=(0.70, 0.08, 0.07, 1), specular=0.45, shininess=0.55,
                          roughness=0.35)
    M["o2"] = k.material("gas_o2_green", rgba=(0.10, 0.55, 0.22, 1), specular=0.4, shininess=0.5)
    M["air"] = k.material("gas_air_yellow", rgba=(0.90, 0.75, 0.10, 1), specular=0.4, shininess=0.5)
    M["vac"] = k.material("gas_vac_white", rgba=(0.92, 0.92, 0.92, 1), specular=0.4, shininess=0.5)
    M["outlet_red"] = k.material("outlet_red", rgba=(0.78, 0.10, 0.10, 1), specular=0.4, shininess=0.5)
    M["sharps"] = k.material("sharps_yellow", rgba=(0.95, 0.78, 0.05, 1), specular=0.4, shininess=0.5)
    M["upholstery"] = k.material("upholstery", rgba=(0.28, 0.36, 0.50, 1), specular=0.25, shininess=0.35,
                                 roughness=0.55)
    M["bin"] = k.material("bin_grey", rgba=(0.62, 0.64, 0.66, 1), specular=0.5, shininess=0.6, metallic=0.6,
                          roughness=0.35)
    M["gel"] = k.material("gel_bottle", rgba=(0.30, 0.55, 0.85, 0.85), specular=0.6, shininess=0.7, roughness=0.2)
    M["counter_top"] = k.material("counter_top", rgba=(0.86, 0.86, 0.84, 1), specular=0.5, shininess=0.6,
                                  reflectance=0.06, roughness=0.3)
    M["blind"] = k.material("blind_slat", rgba=(0.88, 0.88, 0.86, 1), specular=0.3, shininess=0.3)
    M["cart_plate"] = k.material("cart_plate", rgba=(0.30, 0.32, 0.35, 1), specular=0.5, shininess=0.5,
                                 metallic=0.7, roughness=0.35)
    M["estop_red"] = k.material("estop_red", rgba=(0.85, 0.05, 0.05, 1), specular=0.6, shininess=0.7)
    M["estop_yellow"] = k.material("estop_yellow", rgba=(0.98, 0.82, 0.05, 1), specular=0.5, shininess=0.6)
    return M


# ====================================================================================== room shell
def room(k: Kit, M: dict) -> None:
    X, Y, H, T = L.ROOM_X, L.ROOM_Y, L.ROOM_H, L.WALL_T
    w = k.spec.worldbody
    # Floor: a finite plane that also covers the corridor seen through the door.
    k._geom(w, "scene_floor", mujoco.mjtGeom.mjGEOM_PLANE, (3.6, 4.2, 0.05), (0.4, -0.9, 0), Q_UP, M["floor"],
            None, False, None)

    walls = k.body("scene_walls")
    t2 = T / 2
    # West (head) wall, full.
    k.box(walls, "scene_wall_west", (t2, Y + T, H / 2), (-X - t2, 0, H / 2), mat=M["wall_accent"])
    # North wall, full.
    k.box(walls, "scene_wall_north", (X + T, t2, H / 2), (0, Y + t2, H / 2), mat=M["wall"])
    # South wall (robot side) with the door opening x in [1.6, 2.5], z in [0, 2.2].
    dx0, dx1 = L.DOOR_X
    seg = (dx0 - (-X - T)) / 2
    k.box(walls, "scene_wall_south", (seg, t2, H / 2), (-X - T + seg, -Y - t2, H / 2), mat=M["wall"])
    k.box(walls, "scene_wall_south_header", ((dx1 + T - dx0) / 2, t2, (H - L.DOOR_H) / 2),
          ((dx0 + dx1 + T) / 2, -Y - t2, (H + L.DOOR_H) / 2), mat=M["wall"])
    # East (foot) wall with the window opening.
    wy0, wy1 = L.WINDOW_Y
    wz0, wz1 = L.WINDOW_Z
    ex = X + t2
    k.box(walls, "scene_wall_east_s", (t2, (wy0 - (-Y - T)) / 2, H / 2), (ex, (wy0 + (-Y - T)) / 2, H / 2),
          mat=M["wall"])
    k.box(walls, "scene_wall_east_n", (t2, (Y + T - wy1) / 2, H / 2), (ex, (wy1 + Y + T) / 2, H / 2), mat=M["wall"])
    k.box(walls, "scene_wall_east_low", (t2, (wy1 - wy0) / 2, wz0 / 2), (ex, (wy0 + wy1) / 2, wz0 / 2),
          mat=M["wall"])
    k.box(walls, "scene_wall_east_high", (t2, (wy1 - wy0) / 2, (H - wz1) / 2), (ex, (wy0 + wy1) / 2, (H + wz1) / 2),
          mat=M["wall"])
    # Ceiling (lay-in tile grid).
    k.box(walls, "scene_ceiling", (X + T, Y + T, 0.03), (0, 0, H + 0.03), mat=M["ceiling"], decor=True)

    # Rubber cove base + vinyl crash rail around the perimeter (decorative detail).
    for nm, half, pos in (
        ("west", (0.006, Y, 0.05), (-X + 0.006, 0, 0.05)),
        ("north", (X, 0.006, 0.05), (0, Y - 0.006, 0.05)),
        ("south", ((dx0 + X) / 2, 0.006, 0.05), ((dx0 - X) / 2, -Y + 0.006, 0.05)),
        ("east_s", (0.006, (wy0 + Y) / 2, 0.05), (X - 0.006, (wy0 - Y) / 2, 0.05)),
        ("east_n", (0.006, (Y - wy0) / 2, 0.05), (X - 0.006, (Y + wy0) / 2, 0.05)),
    ):
        k.box(walls, f"scene_cove_{nm}", half, pos, mat=M["rubber"], decor=True)
    for nm, half, pos in (
        ("north", (X - 0.02, 0.012, 0.07), (0, Y - 0.012, 0.92)),
        ("south", ((dx0 + X) / 2 - 0.05, 0.012, 0.07), ((dx0 - X) / 2 - 0.03, -Y + 0.012, 0.92)),
        ("east_s", (0.012, (wy0 + Y) / 2 - 0.05, 0.07), (X - 0.012, (wy0 - Y) / 2 + 0.02, 0.80)),
    ):
        k.box(walls, f"scene_crashrail_{nm}", half, pos, mat=M["guard"], decor=True)

    # Corridor seen through the open sliding door (decorative, outside the bay).
    cor = k.body("scene_corridor")
    k.box(cor, "scene_corridor_far_wall", (1.8, 0.06, H / 2), (1.6, -Y - 1.85, H / 2), mat=M["wall"], decor=True)
    k.box(cor, "scene_corridor_wall_e", (0.06, 0.95, H / 2), (X + 0.9, -Y - 0.9, H / 2), mat=M["wall"], decor=True)
    k.box(cor, "scene_corridor_ceiling", (1.8, 0.95, 0.03), (1.6, -Y - 0.9, H + 0.03), mat=M["ceiling"], decor=True)
    k.box(cor, "scene_corridor_rail", (1.7, 0.012, 0.07), (1.6, -Y - 1.78, 0.92), mat=M["guard"], decor=True)
    k.box(cor, "scene_corridor_lamp", (0.6, 0.15, 0.01), (1.7, -Y - 0.9, H - 0.005), mat=M["lamp"], decor=True)

    # Ceiling details: dimmed troffers, supply diffuser, smoke detector, sprinklers, overhead-light ceiling plate.
    ceil = k.body("scene_ceiling_fixtures")
    for i, (cx, cy) in enumerate(((-1.2, 1.2), (1.2, 1.2), (-1.2, -1.2), (1.2, -1.2))):
        k.box(ceil, f"scene_troffer_{i}_frame", (0.31, 0.61, 0.012), (cx, cy, H - 0.012), mat=M["plastic"], decor=True)
        k.box(ceil, f"scene_troffer_{i}_lens", (0.28, 0.58, 0.004), (cx, cy, H - 0.025), mat=M["troffer"], decor=True)
    k.box(ceil, "scene_diffuser", (0.30, 0.30, 0.012), (1.4, -0.1, H - 0.012), mat=M["plastic"], decor=True)
    for i in range(4):
        k.box(ceil, f"scene_diffuser_slot_{i}", (0.26 - 0.06 * i, 0.26 - 0.06 * i, 0.002),
              (1.4, -0.1, H - 0.025 - 0.003 * i), rgba=(0.55 - 0.08 * i, 0.56 - 0.08 * i, 0.57 - 0.08 * i, 1),
              decor=True)
    k.cyl(ceil, "scene_smoke_detector", 0.065, 0.02, (0.9, 0.9, H - 0.02), mat=M["plastic"], decor=True)
    k.sphere(ceil, "scene_smoke_led", 0.004, (0.95, 0.9, H - 0.04), mat=M["led_green"], decor=True)
    for i, (sx, sy) in enumerate(((-1.8, 0.0), (0.0, 1.6), (1.8, 0.0), (0.0, -1.6))):
        k.cyl(ceil, f"scene_sprinkler_{i}", 0.025, 0.008, (sx, sy, H - 0.008), mat=M["chrome"], decor=True)
        k.cyl(ceil, f"scene_sprinkler_{i}_head", 0.008, 0.02, (sx, sy, H - 0.03), mat=M["chrome"], decor=True)
    # Ceiling patient-lift rail (common in ICU bays), running head-to-foot over the bed.
    k.box(ceil, "scene_lift_rail", (1.6, 0.04, 0.035), (0.0, 0.0, H - 0.035), mat=M["alu"], decor=True)


def window(k: Kit, M: dict) -> None:
    X, T = L.ROOM_X, L.WALL_T
    wy0, wy1 = L.WINDOW_Y
    wz0, wz1 = L.WINDOW_Z
    cy, cz = (wy0 + wy1) / 2, (wz0 + wz1) / 2
    hw, hh = (wy1 - wy0) / 2, (wz1 - wz0) / 2
    b = k.body("scene_window", pos=(X + T / 2, cy, cz), mass=L.MASSES_KG["scene_window"], size_full=(T, 2 * hw, 2 * hh))
    f = 0.035
    k.box(b, "scene_window_frame_top", (T / 2 + 0.01, hw + f, f), (0, 0, hh), mat=M["alu"])
    k.box(b, "scene_window_frame_bot", (T / 2 + 0.01, hw + f, f), (0, 0, -hh), mat=M["alu"])
    k.box(b, "scene_window_frame_l", (T / 2 + 0.01, f, hh), (0, -hw, 0), mat=M["alu"])
    k.box(b, "scene_window_frame_r", (T / 2 + 0.01, f, hh), (0, hw, 0), mat=M["alu"])
    k.box(b, "scene_window_mullion", (T / 2, 0.02, hh), (0, 0, 0), mat=M["alu"])
    k.box(b, "scene_window_sill", (0.10, hw + 0.06, 0.018), (-T / 2 - 0.05, 0, -hh - 0.018), mat=M["counter_top"])
    k.box(b, "scene_window_glass", (0.004, hw, hh), (0.02, 0, 0), mat=M["glass"], decor=True)
    # Venetian blind half lowered (upper 40 % of the opening), slats tilted.
    k.box(b, "scene_blind_headrail", (0.03, hw, 0.025), (-T / 2 - 0.04, 0, hh - 0.03), mat=M["blind"], decor=True)
    nslat = 14
    for i in range(nslat):
        z = hh - 0.07 - i * 0.04
        k.box(b, f"scene_blind_slat_{i}", (0.024, hw - 0.01, 0.0015), (-T / 2 - 0.04, 0, z),
              axis_quat((0, 1, 0), 35), mat=M["blind"], decor=True)
    k.box(b, "scene_blind_bottomrail", (0.03, hw - 0.01, 0.006), (-T / 2 - 0.04, 0, hh - 0.07 - nslat * 0.04),
          mat=M["blind"], decor=True)
    # Night skyline backdrop (emissive, illustrative) 1.2 m outside the glass.
    mesh = k.quad_mesh("night_city", 5.0, 2.5)
    k.quad(k.spec.worldbody, "scene_window_backdrop", mesh, (X + 1.3, cy, cz + 0.2), _quad_upright(Q_FACE_NX, 0),
           M["night"])


def door(k: Kit, M: dict) -> None:
    Y, T = L.ROOM_Y, L.WALL_T
    dx0, dx1 = L.DOOR_X
    b = k.body("scene_door", pos=(0, 0, 0), mass=L.MASSES_KG["scene_door"], size_full=(0.9, 0.05, 2.1))
    yf = -Y - T / 2
    k.box(b, "scene_door_jamb_w", (0.03, T / 2 + 0.015, L.DOOR_H / 2), (dx0 + 0.03, yf, L.DOOR_H / 2), mat=M["alu"])
    k.box(b, "scene_door_jamb_e", (0.03, T / 2 + 0.015, L.DOOR_H / 2), (dx1 - 0.03, yf, L.DOOR_H / 2), mat=M["alu"])
    k.box(b, "scene_door_head", ((dx1 - dx0) / 2, T / 2 + 0.015, 0.03), ((dx0 + dx1) / 2, yf, L.DOOR_H - 0.03),
          mat=M["alu"])
    k.box(b, "scene_door_track", ((dx1 - dx0) + 0.1, 0.03, 0.05), (dx0 - 0.1, -Y - T - 0.05, L.DOOR_H + 0.08),
          mat=M["alu"], decor=True)
    # Glass sliding leaf, open: parked outside the bay over the solid wall (x in [0.75, 1.65]).
    lx = dx0 - 0.42
    ly = -Y - T - 0.05
    k.box(b, "scene_door_leaf_glass", (0.42, 0.008, 1.0), (lx, ly, 1.05), mat=M["glass"], decor=True)
    for nm, half, pos in (("t", (0.45, 0.02, 0.03), (lx, ly, 2.08)), ("b", (0.45, 0.02, 0.06), (lx, ly, 0.06)),
                          ("w", (0.03, 0.02, 1.07), (lx - 0.42, ly, 1.07)), ("e", (0.03, 0.02, 1.07),
                                                                              (lx + 0.42, ly, 1.07))):
        k.box(b, f"scene_door_leaf_{nm}", half, pos, mat=M["alu"], decor=True)
    k.box(b, "scene_door_pull", (0.012, 0.03, 0.30), (lx + 0.36, ly + 0.03, 1.05), mat=M["chrome"], decor=True)
    # Room-number plate and a hand-sanitiser dispenser by the door (inside).
    k.box(b, "scene_door_sign", (0.10, 0.004, 0.05), (dx0 - 0.20, -Y + 0.004, 1.62), mat=M["plastic_dark"],
          decor=True)
    san = k.body("scene_sanitizer", pos=(dx0 - 0.20, -Y + 0.05, 1.20), mass=L.MASSES_KG["scene_sanitizer"],
                 size_full=(0.12, 0.1, 0.25))
    k.box(san, "scene_sanitizer_body", (0.055, 0.045, 0.12), (0, 0, 0), mat=M["plastic"], decor=True)
    k.box(san, "scene_sanitizer_window", (0.02, 0.002, 0.04), (0, 0.046, 0.02), mat=M["gel"], decor=True)
    k.box(san, "scene_sanitizer_lever", (0.04, 0.02, 0.015), (0, 0.03, -0.11), mat=M["plastic_grey"], decor=True)


# ====================================================================================== furniture
def bed(k: Kit, M: dict) -> None:
    top = L.MATTRESS_TOP
    hl, hw = L.MATTRESS_LEN / 2, L.MATTRESS_WID / 2
    b = k.body("scene_bed", mass=L.MASSES_KG["scene_bed"], size_full=(2.2, 1.0, 0.7))
    mz = top - L.MATTRESS_THK / 2
    # Mattress is its own body so its mass is visible in the model.
    mt = k.body("scene_mattress", pos=(0, 0, mz), mass=L.MASSES_KG["scene_mattress"],
                size_full=(L.MATTRESS_LEN, L.MATTRESS_WID, L.MATTRESS_THK), parent=b)
    k.box(mt, "scene_mattress_core", (hl, hw, L.MATTRESS_THK / 2), mat=M["vinyl"])
    # Fitted sheet: slightly larger, covering the top and upper sides (decorative skin).
    k.box(mt, "scene_mattress_sheet", (hl + 0.004, hw + 0.004, 0.035), (0, 0, L.MATTRESS_THK / 2 - 0.031),
          mat=M["sheet"], decor=True)
    deck = top - L.MATTRESS_THK
    k.box(b, "scene_bed_deck", (hl - 0.02, hw - 0.01, 0.025), (0, 0, deck - 0.025), mat=M["plastic_grey"])
    k.box(b, "scene_bed_deck_skirt", (hl - 0.05, hw + 0.01, 0.045), (0, 0, deck - 0.085), mat=M["plastic"])
    # Base: chassis, lift columns, casters with brake pedals.
    k.box(b, "scene_bed_chassis", (0.92, 0.36, 0.05), (0, 0, 0.17), mat=M["plastic_grey"])
    for sx in (-0.55, 0.55):
        k.box(b, f"scene_bed_lift_{'h' if sx < 0 else 'f'}", (0.09, 0.16, (deck - 0.31) / 2),
              (sx, 0, 0.22 + (deck - 0.31) / 2), mat=M["plastic_dark"])
        k.box(b, f"scene_bed_lift_cover_{'h' if sx < 0 else 'f'}", (0.11, 0.18, 0.03), (sx, 0, 0.24),
              mat=M["plastic"], decor=True)
    for i, (cx, cy) in enumerate(((-0.86, -0.36), (-0.86, 0.36), (0.86, -0.36), (0.86, 0.36))):
        k.box(b, f"scene_bed_caster_fork_{i}", (0.03, 0.02, 0.035), (cx, cy, 0.105), mat=M["steel"], decor=True)
        k.cyl(b, f"scene_bed_caster_{i}", 0.06, 0.022, (cx, cy, 0.06), axis_quat((1, 0, 0), 90), mat=M["rubber"])
    k.box(b, "scene_bed_brake_pedal", (0.10, 0.03, 0.012), (0.95, -0.25, 0.14), mat=M["red"], decor=True)
    # Head- and footboards.
    k.box(b, "scene_bed_headboard", (0.022, hw + 0.02, 0.24), (-hl - 0.03, 0, top + 0.12), mat=M["plastic"])
    k.box(b, "scene_bed_headboard_panel", (0.006, hw - 0.04, 0.18), (-hl - 0.006, 0, top + 0.14), mat=M["wood"],
          decor=True)
    k.box(b, "scene_bed_footboard", (0.025, hw + 0.02, 0.16), (hl + 0.035, 0, top + 0.04), mat=M["plastic"])
    k.box(b, "scene_bed_footboard_panel", (0.004, hw - 0.06, 0.11), (hl + 0.063, 0, top + 0.05), mat=M["wood"],
          decor=True)
    k.box(b, "scene_bed_foot_controls", (0.004, 0.16, 0.05), (hl + 0.064, -0.18, top + 0.05), mat=M["bezel"],
          decor=True)
    k.sphere(b, "scene_bed_foot_led", 0.006, (hl + 0.068, -0.08, top + 0.07), mat=M["led_green"], decor=True)
    # Side rails: patient side (+Y) raised 0.28 m above the mattress; robot side (-Y) lowered below the mattress.
    rail_top_up = top + L.RAIL_ABOVE_MATTRESS
    rail_top_dn = top - 0.10
    for side, yy, rt in (("p", hw + 0.04, rail_top_up), ("r", -hw - 0.04, rail_top_dn)):
        for seg, (x0, x1) in (("head", (-0.95, -0.28)), ("foot", (0.12, 0.78))):
            nm = f"scene_bed_rail_{side}_{seg}"
            k.box(b, nm, ((x1 - x0) / 2, 0.012, 0.10), ((x0 + x1) / 2, yy, rt - 0.10), mat=M["plastic"])
            k.box(b, nm + "_window", ((x1 - x0) / 2 - 0.06, 0.013, 0.04), ((x0 + x1) / 2, yy, rt - 0.11),
                  mat=M["plastic_grey"], decor=True)
            k.capsule_ft(b, nm + "_grip", (x0 + 0.02, yy, rt), (x1 - 0.02, yy, rt), 0.016, mat=M["plastic"], decor=True)
            for px in (x0 + 0.07, x1 - 0.07):
                k.capsule_ft(b, nm + f"_post_{int(px * 100)}", (px, yy, deck - 0.05), (px, yy, rt - 0.2), 0.012,
                             mat=M["alu"], decor=True)
    # Nurse control panel on the outside of the patient-side head rail + hanging pendant.
    k.box(b, "scene_bed_rail_panel", (0.10, 0.004, 0.05), (-0.6, hw + 0.057, rail_top_up - 0.11), mat=M["bezel"],
          decor=True)
    k.polyline(b, "scene_bed_pendant_cord", [(-0.45, hw + 0.05, rail_top_up), (-0.44, hw + 0.08, rail_top_up - 0.12),
                                             (-0.43, hw + 0.09, rail_top_up - 0.22)], 0.004, mat=M["plastic_dark"])
    k.box(b, "scene_bed_pendant", (0.03, 0.015, 0.06), (-0.43, hw + 0.09, rail_top_up - 0.28), mat=M["plastic"],
          decor=True)
    # Pillow (decorative; the patient model rests its head here).
    k.ellipsoid(b, "scene_bed_pillow", (0.20, 0.30, 0.035), (-0.84, 0, top + 0.005), mat=M["pillow"], decor=True)
    # Folded blanket draped over the footboard.
    k.box(b, "scene_bed_blanket_fold", (0.07, hw - 0.03, 0.03), (hl + 0.035, 0, top + 0.22), mat=M["blanket"],
          decor=True)
    k.box(b, "scene_bed_blanket_drape", (0.012, hw - 0.03, 0.12), (hl + 0.105, 0, top + 0.10), mat=M["blanket"],
          decor=True)


def robot_cart(k: Kit, M: dict) -> None:
    cx, cy = L.CART_CENTRE_XY
    sx, sy = L.CART_SIZE_XY
    top = L.ROBOT_MOUNT_POS[2]
    b = k.body("scene_robot_cart", pos=(cx, cy, 0), mass=L.MASSES_KG["scene_robot_cart"], size_full=(sx, sy, top))
    pt = 0.035
    k.box(b, "scene_cart_top", (sx / 2, sy / 2, pt / 2), (0, 0, top - pt / 2), mat=M["cart_plate"])
    k.box(b, "scene_cart_top_edge", (sx / 2 + 0.006, sy / 2 + 0.006, 0.006), (0, 0, top - pt - 0.004),
          mat=M["rubber"], decor=True)
    # Steel column (the arm's reaction load path) and a utility drawer.
    k.box(b, "scene_cart_column", (0.13, 0.11, (top - pt - 0.16) / 2), (0, 0, 0.16 + (top - pt - 0.16) / 2),
          mat=M["steel"])
    k.box(b, "scene_cart_drawer", (0.20, 0.17, 0.07), (0, 0, top - pt - 0.09), mat=M["plastic"])
    k.box(b, "scene_cart_drawer_handle", (0.08, 0.008, 0.008), (0, -0.18, top - pt - 0.09), mat=M["chrome"],
          decor=True)
    k.box(b, "scene_cart_base", (sx / 2, sy / 2, 0.03), (0, 0, 0.13), mat=M["cart_plate"])
    k.box(b, "scene_cart_base_cover", (sx / 2 - 0.03, sy / 2 - 0.03, 0.006), (0, 0, 0.166), mat=M["rubber"],
          decor=True)
    for i, (dx, dy) in enumerate(((-1, -1), (-1, 1), (1, -1), (1, 1))):
        px, py = dx * (sx / 2 - 0.05), dy * (sy / 2 - 0.05)
        k.cyl(b, f"scene_cart_caster_{i}", 0.05, 0.02, (px, py, 0.05), axis_quat((1, 0, 0), 90), mat=M["rubber"])
        k.box(b, f"scene_cart_caster_fork_{i}", (0.025, 0.03, 0.03), (px, py, 0.085), mat=M["steel"], decor=True)
        k.box(b, f"scene_cart_caster_lock_{i}", (0.02, 0.012, 0.006), (px + 0.03 * dx, py, 0.075), mat=M["red"],
              decor=True)
    # Push handle on the side away from the bed.
    for hx in (-0.18, 0.18):
        k.capsule_ft(b, f"scene_cart_handle_post_{'w' if hx < 0 else 'e'}", (hx, -sy / 2, top - 0.08),
                     (hx, -sy / 2 - 0.05, top - 0.02), 0.012, mat=M["chrome"], decor=True)
    k.capsule_ft(b, "scene_cart_handle", (-0.20, -sy / 2 - 0.05, top - 0.02), (0.20, -sy / 2 - 0.05, top - 0.02),
                 0.014, mat=M["chrome"], decor=True)
    # Cart-mounted emergency-stop housing (decorative prop: it is NOT wired to anything in the simulation).
    k.box(b, "scene_cart_estop_box", (0.04, 0.035, 0.035), (0.20, -sy / 2 + 0.035, top + 0.035), mat=M["estop_yellow"],
          decor=True)
    k.cyl(b, "scene_cart_estop_cap", 0.022, 0.012, (0.20, -sy / 2 + 0.035, top + 0.082), mat=M["estop_red"],
          decor=True)
    # Gel bottle on the cart top (contract: 0.28 kg). Top-level body (child of world, not of the cart) so that
    # world.scene.enable_free_gel_bottle() can give it a free joint for the Tier-B hand-over; static by default.
    gx, gy = 0.17, -0.12
    gb = k.body("scene_gel_bottle", pos=(cx + gx, cy + gy, top), mass=L.MASSES_KG["scene_gel_bottle"],
                size_full=(0.06, 0.06, 0.19), com=(0, 0, 0.08))
    k.cyl(gb, "scene_gel_body", 0.03, 0.075, (0, 0, 0.075), mat=M["gel"])
    k.cyl(gb, "scene_gel_cap", 0.018, 0.012, (0, 0, 0.162), mat=M["plastic"], decor=True)
    k.cyl(gb, "scene_gel_nozzle", 0.006, 0.014, (0, 0, 0.188), mat=M["plastic"], decor=True)
    # Robot mount site (contract, exact): Gen3 base_link attaches here.
    # Bolt circle ring under the robot base (decorative).
    k.cyl(b, "scene_cart_mount_ring", 0.065, 0.002, (L.ROBOT_MOUNT_POS[0] - cx, L.ROBOT_MOUNT_POS[1] - cy, top + 0.001),
          mat=M["alu"], decor=True)


def chair(k: Kit, M: dict) -> None:
    b = k.body("scene_chair", pos=(1.75, 0.90, 0), quat=yaw_quat(180), mass=L.MASSES_KG["scene_chair"],
               size_full=(0.75, 0.75, 1.1))
    k.box(b, "scene_chair_seat", (0.27, 0.26, 0.07), (0, 0, 0.42), mat=M["upholstery"])
    k.box(b, "scene_chair_back", (0.07, 0.26, 0.30), (0.24, 0, 0.78), axis_quat((0, 1, 0), 10), mat=M["upholstery"])
    for sy in (-0.31, 0.31):
        k.box(b, f"scene_chair_arm_{'l' if sy < 0 else 'r'}", (0.27, 0.05, 0.12), (0.02, sy, 0.50), mat=M["upholstery"])
        k.box(b, f"scene_chair_armcap_{'l' if sy < 0 else 'r'}", (0.25, 0.045, 0.012), (0.02, sy, 0.63),
              mat=M["wood"], decor=True)
    k.box(b, "scene_chair_base", (0.30, 0.34, 0.15), (0.02, 0, 0.18), mat=M["plastic_dark"])
    for i, (fx, fy) in enumerate(((-0.25, -0.30), (-0.25, 0.30), (0.27, -0.30), (0.27, 0.30))):
        k.cyl(b, f"scene_chair_foot_{i}", 0.025, 0.015, (fx, fy, 0.015), mat=M["rubber"], decor=True)


def sink(k: Kit, M: dict) -> None:
    Y = L.ROOM_Y
    b = k.body("scene_sink", pos=(1.95, Y - 0.27, 0), mass=L.MASSES_KG["scene_sink"], size_full=(0.7, 0.55, 0.9))
    k.box(b, "scene_sink_vanity", (0.33, 0.26, 0.42), (0, 0, 0.42), mat=M["wood"])
    k.box(b, "scene_sink_top", (0.35, 0.28, 0.02), (0, 0, 0.86), mat=M["counter_top"])
    k.box(b, "scene_sink_basin_rim", (0.22, 0.17, 0.008), (0, -0.02, 0.882), mat=M["steel"], decor=True)
    k.box(b, "scene_sink_basin", (0.19, 0.14, 0.004), (0, -0.02, 0.80), mat=M["steel"], decor=True)
    k.cyl(b, "scene_sink_drain", 0.02, 0.002, (0, -0.02, 0.806), mat=M["chrome"], decor=True)
    k.capsule_ft(b, "scene_sink_faucet_riser", (0, 0.2, 0.88), (0, 0.2, 1.12), 0.013, mat=M["chrome"], decor=True)
    k.capsule_ft(b, "scene_sink_faucet_neck", (0, 0.2, 1.12), (0, 0.06, 1.10), 0.012, mat=M["chrome"], decor=True)
    k.capsule_ft(b, "scene_sink_faucet_spout", (0, 0.06, 1.10), (0, 0.04, 1.03), 0.010, mat=M["chrome"], decor=True)
    for sx in (-0.09, 0.09):
        k.capsule_ft(b, f"scene_sink_wrist_lever_{'l' if sx < 0 else 'r'}", (sx, 0.18, 0.95), (sx * 1.8, 0.12, 0.96),
                     0.008, mat=M["chrome"], decor=True)
    # Wall: soap + paper-towel dispensers, glove-box holder.
    k.box(b, "scene_soap_dispenser", (0.055, 0.045, 0.11), (-0.22, 0.225, 1.20), mat=M["plastic"], decor=True)
    k.box(b, "scene_towel_dispenser", (0.16, 0.06, 0.18), (0.22, 0.21, 1.35), mat=M["steel"], decor=True)
    k.box(b, "scene_towel_slot", (0.10, 0.004, 0.005), (0.22, 0.148, 1.18), mat=M["sheet"], decor=True)
    k.box(b, "scene_glove_holder", (0.23, 0.05, 0.08), (0.0, 0.22, 1.62), mat=M["steel"], decor=True)
    for i, col in enumerate(((0.55, 0.45, 0.80, 1), (0.30, 0.55, 0.85, 1), (0.85, 0.85, 0.90, 1))):
        k.box(b, f"scene_glove_box_{i}", (0.065, 0.045, 0.06), (-0.15 + 0.15 * i, 0.19, 1.64), rgba=col, decor=True)


def bins(k: Kit, M: dict) -> None:
    b = k.body("scene_bin", pos=(-1.15, -1.95, 0), mass=L.MASSES_KG["scene_bin"], size_full=(0.35, 0.35, 0.6))
    k.cyl(b, "scene_bin_body", 0.16, 0.28, (0, 0, 0.29), mat=M["bin"])
    k.cyl(b, "scene_bin_lid", 0.165, 0.012, (0, 0, 0.585), mat=M["bin"], decor=True)
    k.box(b, "scene_bin_pedal", (0.05, 0.04, 0.01), (0, -0.18, 0.03), mat=M["plastic_dark"], decor=True)
    k.box(b, "scene_bin_label", (0.07, 0.002, 0.04), (0, -0.162, 0.40), rgba=(0.95, 0.80, 0.10, 1), decor=True)
    # Wall-mounted sharps container (north wall, next to the counter).
    s = k.body("scene_sharps", pos=(1.25, L.ROOM_Y - 0.09, 1.30), mass=L.MASSES_KG["scene_sharps"],
               size_full=(0.27, 0.15, 0.30))
    k.box(s, "scene_sharps_bracket", (0.15, 0.012, 0.17), (0, 0.075, 0), mat=M["steel"], decor=True)
    k.box(s, "scene_sharps_body", (0.13, 0.07, 0.15), (0, 0, 0), mat=M["sharps"], decor=True)
    k.box(s, "scene_sharps_lid", (0.13, 0.075, 0.02), (0, 0, 0.16), mat=M["outlet_red"], decor=True)


def curtains(k: Kit, M: dict) -> None:
    """Cubicle curtains on ceiling tracks, pushed back (bunched) to the head-end corners."""
    H = L.ROOM_H
    for tag, y, (x0, x1) in (("a", -1.98, (-2.42, -1.92)), ("b", 1.98, (-2.42, -1.95))):
        name = f"scene_curtain_{tag}"
        b = k.body(name, pos=(0, 0, 0), mass=L.MASSES_KG[name], size_full=(0.5, 0.2, 2.3))
        k.box(b, f"{name}_track", (2.2, 0.018, 0.012), (-0.25, y, H - 0.012), mat=M["alu"], decor=True)
        n = 11
        for i in range(n):
            x = x0 + (x1 - x0) * i / (n - 1)
            off = 0.04 if i % 2 else -0.04
            k.box(b, f"{name}_fold_{i}", (0.035, 0.012, 1.02), (x, y + off, H - 0.48 - 1.02),
                  axis_quat((0, 0, 1), 55 if i % 2 else -55), mat=M["curtain"], decor=True)
            k.capsule_ft(b, f"{name}_hook_{i}", (x, y, H - 0.03), (x, y + off * 0.5, H - 0.46), 0.004, mat=M["chrome"],
                         decor=True)
        # Mesh panel at the top of the curtain (typical of hospital cubicle curtains).
        k.box(b, f"{name}_mesh", ((x1 - x0) / 2 + 0.04, 0.02, 0.22), ((x0 + x1) / 2, y, H - 0.27),
              rgba=(0.92, 0.93, 0.93, 0.55), decor=True)


def counter(k: Kit, M: dict) -> None:
    Y = L.ROOM_Y
    b = k.body("scene_counter", pos=(0.35, Y - 0.30, 0), mass=L.MASSES_KG["scene_counter"], size_full=(1.4, 0.6, 2.1))
    k.box(b, "scene_counter_base", (0.70, 0.28, 0.43), (0, 0, 0.43), mat=M["wood"])
    k.box(b, "scene_counter_top", (0.72, 0.30, 0.02), (0, 0, 0.88), mat=M["counter_top"])
    k.box(b, "scene_counter_toe", (0.69, 0.27, 0.05), (0, 0.02, 0.05), mat=M["rubber"], decor=True)
    for i, x in enumerate((-0.46, 0.0, 0.46)):
        k.box(b, f"scene_counter_door_gap_{i}", (0.002, 0.281, 0.36), (x + 0.23, 0, 0.47), mat=M["plastic_dark"],
              decor=True)
        k.box(b, f"scene_counter_pull_{i}", (0.06, 0.01, 0.008), (x, -0.29, 0.78), mat=M["chrome"], decor=True)
    k.box(b, "scene_wallcab", (0.70, 0.17, 0.33), (0, 0.13, 1.82), mat=M["wood"])
    for i, x in enumerate((-0.35, 0.35)):
        k.box(b, f"scene_wallcab_pull_{i}", (0.008, 0.01, 0.06), (x + (0.3 if i == 0 else -0.3), -0.045, 1.58),
              mat=M["chrome"], decor=True)
    k.box(b, "scene_wallcab_gap", (0.002, 0.171, 0.33), (0, 0.13, 1.82), mat=M["plastic_dark"], decor=True)
    # Under-cabinet task light (emissive strip) and supplies on the counter.
    k.box(b, "scene_wallcab_light", (0.6, 0.02, 0.004), (0, 0.05, 1.485), mat=M["lamp"], decor=True)
    k.box(b, "scene_counter_supply_tray", (0.18, 0.12, 0.04), (-0.35, 0.02, 0.94), mat=M["plastic"], decor=True)
    for i in range(4):
        k.box(b, f"scene_counter_pack_{i}", (0.03, 0.08, 0.006), (-0.45 + 0.065 * i, 0.02, 0.985),
              rgba=(0.85, 0.88, 0.92, 1), decor=True)
    k.cyl(b, "scene_counter_jar", 0.05, 0.09, (0.2, 0.05, 0.99), mat=M["glass"], decor=True)
    k.box(b, "scene_counter_keyboard", (0.20, 0.07, 0.01), (0.45, -0.05, 0.91), mat=M["plastic_dark"], decor=True)
    k.box(b, "scene_counter_terminal", (0.27, 0.02, 0.17), (0.45, 0.12, 1.12), axis_quat((1, 0, 0), -8),
          mat=M["bezel"], decor=True)
    k.box(b, "scene_counter_terminal_screen", (0.25, 0.002, 0.15), (0.45, 0.098, 1.12), axis_quat((1, 0, 0), -8),
          mat=M["vent_screen"], decor=True)
    k.box(b, "scene_counter_terminal_stand", (0.03, 0.06, 0.07), (0.45, 0.15, 0.96), mat=M["plastic_dark"],
          decor=True)


def bedside(k: Kit, M: dict) -> None:
    b = k.body("scene_bedside_cabinet", pos=(-1.55, 1.30, 0), mass=L.MASSES_KG["scene_bedside_cabinet"],
               size_full=(0.45, 0.45, 0.82))
    k.box(b, "scene_bedside_body", (0.22, 0.22, 0.38), (0, 0, 0.42), mat=M["wood"])
    k.box(b, "scene_bedside_top", (0.235, 0.235, 0.015), (0, 0, 0.815), mat=M["counter_top"])
    k.box(b, "scene_bedside_drawer_gap", (0.221, 0.002, 0.18), (0, -0.002, 0.52), mat=M["plastic_dark"], decor=True)
    k.box(b, "scene_bedside_pull", (0.07, 0.012, 0.008), (0, -0.23, 0.70), mat=M["chrome"], decor=True)
    k.cyl(b, "scene_bedside_jug", 0.055, 0.10, (-0.08, 0.05, 0.93), mat=M["plastic"], decor=True)
    k.cyl(b, "scene_bedside_cup", 0.035, 0.05, (0.09, -0.05, 0.88), rgba=(0.55, 0.70, 0.85, 0.8), decor=True)
    for i in range(4):
        k.cyl(b, f"scene_bedside_caster_{i}", 0.025, 0.012, (0.18 * (1 if i % 2 else -1), 0.18 * (1 if i > 1 else -1),
                                                            0.025), axis_quat((1, 0, 0), 90), mat=M["rubber"],
              decor=True)
    # Overbed table pushed to the foot-end corner (outside the robot reach sphere).
    t = k.body("scene_overbed_table", pos=(1.62, 0.30, 0), quat=yaw_quat(90),
               mass=L.MASSES_KG["scene_overbed_table"], size_full=(0.85, 0.45, 0.95))
    k.box(t, "scene_overbed_top", (0.42, 0.21, 0.018), (0, 0, 0.92), mat=M["wood"])
    k.box(t, "scene_overbed_column", (0.03, 0.05, 0.40), (0.36, 0.12, 0.50), mat=M["steel"])
    k.box(t, "scene_overbed_base", (0.04, 0.24, 0.02), (0.36, 0.0, 0.07), mat=M["steel"])
    for i, (bx, by) in enumerate(((0.36, -0.22), (0.36, 0.22), (-0.30, -0.22), (-0.30, 0.22))):
        k.cyl(t, f"scene_overbed_caster_{i}", 0.03, 0.012, (bx, by, 0.03), axis_quat((1, 0, 0), 90), mat=M["rubber"],
              decor=True)
    k.box(t, "scene_overbed_leg", (0.33, 0.02, 0.02), (0.03, -0.22, 0.07), mat=M["steel"])
    k.box(t, "scene_overbed_leg2", (0.33, 0.02, 0.02), (0.03, 0.22, 0.07), mat=M["steel"])
    k.box(t, "scene_overbed_tissue", (0.11, 0.06, 0.04), (-0.2, 0.05, 0.978), rgba=(0.92, 0.92, 0.95, 1), decor=True)


def clock(k: Kit, M: dict) -> None:
    Y = L.ROOM_Y
    b = k.body("scene_clock", pos=(-0.55, Y - 0.025, 2.20), mass=L.MASSES_KG["scene_clock"], size_full=(0.3, 0.05, 0.3))
    k.cyl(b, "scene_clock_case", 0.15, 0.02, (0, 0, 0), axis_quat((1, 0, 0), 90), mat=M["plastic_dark"], decor=True)
    mesh = k.quad_mesh("clock", 0.29, 0.29)
    k.quad(b, "scene_clock_face", mesh, (0, -0.0205, 0), _quad_upright(Q_FACE_NY, 0), M["clock"])
    k.cyl(b, "scene_clock_glass", 0.145, 0.002, (0, -0.024, 0), axis_quat((1, 0, 0), 90), mat=M["glass"], decor=True)


# ====================================================================================== equipment
def gas_panel(k: Kit, M: dict) -> None:
    X = L.ROOM_X
    b = k.body("scene_gas_panel", pos=(-X + 0.04, 0, 0), mass=L.MASSES_KG["scene_gas_panel"],
               size_full=(0.08, 2.2, 0.9))
    k.box(b, "scene_headwall", (0.03, 1.15, 0.42), (0, 0, 1.40), mat=M["wood"])
    k.box(b, "scene_headwall_trim_top", (0.035, 1.16, 0.015), (0, 0, 1.83), mat=M["alu"], decor=True)
    k.box(b, "scene_headwall_trim_bot", (0.035, 1.16, 0.015), (0, 0, 0.97), mat=M["alu"], decor=True)
    # Reading/exam light bar above the panel (emissive downlight strip).
    k.box(b, "scene_headwall_lightbar", (0.06, 1.0, 0.035), (0.03, 0, 1.95), mat=M["plastic"], decor=True)
    k.box(b, "scene_headwall_lightbar_lens", (0.05, 0.95, 0.003), (0.03, 0, 1.912), mat=M["lamp"], decor=True)
    # Gas outlets: two O2 (green), one medical air (yellow), two vacuum (white), each side of the bed.
    outlets = [("o2", -0.70), ("o2b", 0.62), ("air", -0.52), ("vac", -0.34), ("vacb", 0.44)]
    for nm, y in outlets:
        mk = {"o2": "o2", "o2b": "o2", "air": "air", "vac": "vac", "vacb": "vac"}[nm]
        k.box(b, f"scene_gas_outlet_{nm}_plate", (0.008, 0.055, 0.055), (0.035, y, 1.55), mat=M["steel"], decor=True)
        k.cyl(b, f"scene_gas_outlet_{nm}", 0.025, 0.012, (0.05, y, 1.55), Q_FACE_PX, mat=M[mk], decor=True)
    # O2 flowmeter and a suction regulator with a collection canister (patient's left side, toward -Y).
    k.cyl(b, "scene_o2_flowmeter_tube", 0.016, 0.09, (0.08, -0.70, 1.40), mat=M["glass"], decor=True)
    k.sphere(b, "scene_o2_flowmeter_ball", 0.009, (0.08, -0.70, 1.37), mat=M["led_green"], decor=True)
    k.cyl(b, "scene_o2_flowmeter_knob", 0.018, 0.012, (0.08, -0.70, 1.51), mat=M["o2"], decor=True)
    k.cyl(b, "scene_suction_reg", 0.035, 0.02, (0.07, -0.34, 1.45), Q_FACE_PX, mat=M["plastic"], decor=True)
    k.cyl(b, "scene_suction_gauge", 0.03, 0.002, (0.092, -0.34, 1.45), Q_FACE_PX, rgba=(0.95, 0.95, 0.92, 1),
          decor=True)
    k.cyl(b, "scene_suction_canister", 0.065, 0.11, (0.09, -0.20, 1.18), mat=M["glass"], decor=True)
    k.cyl(b, "scene_suction_canister_lid", 0.068, 0.012, (0.09, -0.20, 1.30), mat=M["led_blue"], decor=True)
    k.polyline(b, "scene_suction_tube", bezier((0.09, -0.20, 1.31), (0.2, -0.25, 1.5), (0.1, -0.34, 1.6),
                                               (0.07, -0.34, 1.47), 8), 0.005, mat=M["tube"])
    # Power outlets (white normal, red emergency-power), data jack, nurse-call jack.
    for i, y in enumerate((-1.0, -0.88, 0.80, 0.92)):
        k.box(b, f"scene_power_outlet_{i}", (0.006, 0.035, 0.055), (0.034, y, 1.15),
              mat=M["outlet_red"] if i % 2 else M["plastic"], decor=True)
    k.box(b, "scene_nurse_call_jack", (0.006, 0.03, 0.03), (0.034, 1.0, 1.35), mat=M["plastic"], decor=True)
    k.box(b, "scene_code_blue_button", (0.006, 0.04, 0.025), (0.034, 1.0, 1.60), mat=M["led_blue"], decor=True)


def iv_pole(k: Kit, M: dict) -> None:
    px, py = L.IV_POLE_XY
    b = k.body("scene_iv_pole", pos=(px, py, 0), mass=L.MASSES_KG["scene_iv_pole"], size_full=(0.6, 0.6, 2.0))
    for i in range(5):
        a = 2 * math.pi * i / 5 + 0.3
        ex, ey = 0.28 * math.cos(a), 0.28 * math.sin(a)
        k.capsule_ft(b, f"scene_iv_leg_{i}", (0, 0, 0.09), (ex, ey, 0.07), 0.014, mat=M["chrome"])
        k.sphere(b, f"scene_iv_caster_{i}", 0.032, (ex, ey, 0.032), mat=M["rubber"])
    k.cyl(b, "scene_iv_hub", 0.04, 0.03, (0, 0, 0.09), mat=M["chrome"], decor=True)
    k.cyl_ft(b, "scene_iv_pole_shaft", (0, 0, 0.09), (0, 0, L.IV_POLE_H), 0.0125, mat=M["chrome"])
    k.cyl(b, "scene_iv_pole_clamp", 0.02, 0.03, (0, 0, 1.45), mat=M["plastic_grey"], decor=True)
    # 4-hook top
    for i in range(4):
        a = math.pi / 2 * i + math.pi / 4
        hx, hy = 0.11 * math.cos(a), 0.11 * math.sin(a)
        k.capsule_ft(b, f"scene_iv_hookarm_{i}", (0, 0, L.IV_POLE_H - 0.02), (hx, hy, L.IV_POLE_H - 0.02), 0.006,
                     mat=M["chrome"], decor=True)
        k.capsule_ft(b, f"scene_iv_hook_{i}", (hx, hy, L.IV_POLE_H - 0.02), (hx * 1.05, hy * 1.05, L.IV_POLE_H + 0.04),
                     0.005, mat=M["chrome"], decor=True)
    # IV bag (translucent, with fluid) + drip chamber + giving set down to the pump.
    bag = k.body("scene_iv_bag", pos=(0.078, 0.078, L.IV_POLE_H - 0.20), mass=L.MASSES_KG["scene_iv_bag"],
                 size_full=(0.12, 0.04, 0.26), parent=b)
    k.box(bag, "scene_iv_bag_film", (0.065, 0.02, 0.13), (0, 0, 0), mat=M["bag"], decor=True)
    k.box(bag, "scene_iv_bag_fluid", (0.058, 0.014, 0.085), (0, 0, -0.035), mat=M["fluid"], decor=True)
    k.box(bag, "scene_iv_bag_label", (0.045, 0.0215, 0.05), (0, 0, 0.03), rgba=(0.95, 0.95, 0.95, 0.9), decor=True)
    k.cyl(bag, "scene_iv_drip_chamber", 0.011, 0.035, (0, 0, -0.18), mat=M["tube"], decor=True)
    # Infusion pump on the pole at z = 1.2, display facing -Y (toward the robot side / nurse reach).
    pz = L.IV_PUMP_Z
    pump = k.body("scene_iv_pump", pos=(0, -0.075, pz), mass=L.MASSES_KG["scene_iv_pump"],
                  size_full=(0.2, 0.13, 0.26), parent=b)
    k.box(pump, "scene_iv_pump_body", (0.10, 0.06, 0.13), (0, 0, 0), mat=M["plastic"])
    k.box(pump, "scene_iv_pump_bezel", (0.085, 0.002, 0.045), (0, -0.061, 0.06), mat=M["bezel"], decor=True)
    k.box(pump, "scene_iv_pump_screen", (0.075, 0.002, 0.035), (0, -0.063, 0.06), mat=M["pump_screen"], decor=True)
    for i in range(3):
        for j in range(3):
            k.box(pump, f"scene_iv_pump_key_{i}{j}", (0.012, 0.004, 0.008), (-0.03 + 0.03 * i, -0.062, -0.02 - 0.024 * j),
                  mat=M["plastic_grey"], decor=True)
    k.sphere(pump, "scene_iv_pump_led", 0.005, (0.07, -0.062, 0.11), mat=M["led_green"], decor=True)
    k.box(pump, "scene_iv_pump_door", (0.02, 0.004, 0.10), (0.075, -0.062, -0.02), mat=M["plastic_grey"], decor=True)
    k.box(pump, "scene_iv_pump_clamp", (0.03, 0.04, 0.03), (0, 0.06, 0), mat=M["plastic_grey"], decor=True)
    # Site the nurse reaches for (contract: site `iv_pump`): centre of the pump's keypad face.
    # Giving set: bag -> pump top, pump bottom -> loop that runs to the patient-side rail (never into the patient).
    k.polyline(b, "scene_iv_line_a", bezier((0.078, 0.078, L.IV_POLE_H - 0.42), (0.10, 0.02, 1.6), (0.07, -0.06, 1.45),
                                            (0.075, -0.075, pz + 0.13), 10), 0.003, mat=M["tube"])
    k.polyline(b, "scene_iv_line_b", bezier((0.075, -0.075, pz - 0.13), (0.10, -0.12, 0.85), (0.30, -0.20, 0.80),
                                            (0.55, -0.12, 0.96), 12), 0.003, mat=M["tube"])


def monitor(k: Kit, M: dict) -> None:
    mx, my, mz = L.MONITOR_POS
    X = L.ROOM_X
    arm = k.body("scene_monitor_arm", mass=L.MASSES_KG["scene_monitor_arm"], size_full=(1.2, 0.1, 0.3))
    # Wall track + articulated arm from the headwall to the monitor (all physical so nothing floats).
    k.box(arm, "scene_monitor_wall_plate", (0.012, 0.09, 0.14), (-X + 0.012, my, 1.86), mat=M["alu"])
    k.capsule_ft(arm, "scene_monitor_arm_1", (-X + 0.03, my, 1.88), (-1.85, my - 0.02, 1.88), 0.028, mat=M["plastic"])
    k.cyl(arm, "scene_monitor_arm_joint", 0.04, 0.035, (-1.85, my - 0.02, 1.88), mat=M["plastic_grey"])
    k.capsule_ft(arm, "scene_monitor_arm_2", (-1.85, my - 0.02, 1.86), (mx - 0.10, my, 1.82), 0.025,
                 mat=M["plastic"])
    k.capsule_ft(arm, "scene_monitor_arm_drop", (mx - 0.10, my, 1.82), (mx - 0.10, my, mz + 0.05), 0.02,
                 mat=M["plastic_grey"])
    b = k.body("scene_monitor", pos=(mx, my, mz), quat=yaw_quat(-12), mass=L.MASSES_KG["scene_monitor"],
               size_full=(0.08, 0.42, 0.32))
    k.box(b, "scene_monitor_housing", (0.04, 0.21, 0.16), (-0.04, 0, 0), mat=M["plastic"])
    k.box(b, "scene_monitor_bezel", (0.004, 0.195, 0.138), (0.002, 0, 0.012), mat=M["bezel"], decor=True)
    mesh = k.quad_mesh("monitor_screen", 0.36, 0.235)
    k.quad(b, "scene_monitor_screen_glass", mesh, (0.0065, 0, 0.012), _quad_upright(Q_FACE_PX, 90),
           M["monitor_screen"])
    k.box(b, "scene_monitor_handle", (0.03, 0.12, 0.012), (-0.02, 0, 0.175), mat=M["plastic_grey"], decor=True)
    k.sphere(b, "scene_monitor_alarm_bar", 0.012, (0.0, 0.17, 0.155), mat=M["led_blue"], decor=True)
    for i in range(4):
        k.box(b, f"scene_monitor_key_{i}", (0.004, 0.018, 0.008), (0.003, -0.12 + 0.05 * i, -0.143),
              mat=M["plastic_grey"], decor=True)
    # Sensor cables hanging from the monitor module rack (end above the bed edge, decorative).
    for i, (col, end) in enumerate((((0.9, 0.9, 0.9, 1), (-0.95, 0.38, 0.92)),
                                    ((0.25, 0.25, 0.27, 1), (-0.90, 0.42, 0.88)),
                                    ((0.30, 0.45, 0.85, 1), (-1.0, 0.45, 0.95)))):
        k.polyline(b, f"scene_monitor_cable_{i}", [list(v) for v in bezier(
            (-0.06, 0.18 - 0.02 * i, -0.15), (-0.05, 0.18, -0.55), (0.25, -0.15, -0.95),
            (end[0] - mx, end[1] - my, end[2] - mz), 10)], 0.0035, rgba=col)


def ventilator(k: Kit, M: dict) -> None:
    vx, vy = L.VENTILATOR_XY
    face_yaw = math.degrees(math.atan2(0.0 - vy, -0.78 - vx))   # turn the screen toward the head of the bed
    b = k.body("scene_ventilator", pos=(vx, vy, 0), quat=yaw_quat(face_yaw), mass=L.MASSES_KG["scene_ventilator"],
               size_full=(0.6, 0.6, 1.5))
    for i in range(5):
        a = 2 * math.pi * i / 5
        ex, ey = 0.30 * math.cos(a), 0.30 * math.sin(a)
        k.capsule_ft(b, f"scene_vent_leg_{i}", (0, 0, 0.10), (ex, ey, 0.08), 0.02, mat=M["plastic_grey"])
        k.sphere(b, f"scene_vent_caster_{i}", 0.04, (ex, ey, 0.04), mat=M["rubber"])
    k.cyl_ft(b, "scene_vent_column", (0, 0, 0.10), (0, 0, 0.82), 0.035, mat=M["alu"])
    k.box(b, "scene_vent_unit", (0.17, 0.20, 0.17), (0.0, 0, 0.99), mat=M["plastic"])
    k.box(b, "scene_vent_unit_panel", (0.002, 0.18, 0.12), (0.171, 0, 0.99), mat=M["plastic_grey"], decor=True)
    k.box(b, "scene_vent_basket", (0.12, 0.16, 0.05), (0.0, 0, 0.55), mat=M["steel"], decor=True)
    # Touchscreen on a short neck, tilted back, facing the bed head.
    k.cyl_ft(b, "scene_vent_neck", (0.02, 0, 1.16), (0.03, 0, 1.24), 0.02, mat=M["plastic_grey"], decor=True)
    tilt = axis_quat((0, 1, 0), -15)
    k.box(b, "scene_vent_screen_housing", (0.03, 0.19, 0.14), (0.04, 0, 1.36), tilt, mat=M["plastic"])
    k.box(b, "scene_vent_screen", (0.002, 0.165, 0.115), (0.071, 0, 1.36 + 0.0), tilt, mat=M["vent_screen"],
          decor=True)
    k.box(b, "scene_vent_knob_bar", (0.02, 0.15, 0.012), (0.08, 0, 1.235), mat=M["plastic_dark"], decor=True)
    k.sphere(b, "scene_vent_status_led", 0.008, (0.04, 0.17, 1.5), mat=M["led_amber"], decor=True)
    # Humidifier chamber and circuit (standby: breathing circuit parked on its holder arm).
    k.cyl(b, "scene_vent_humidifier", 0.06, 0.07, (0.14, -0.20, 0.82), mat=M["glass"], decor=True)
    k.cyl(b, "scene_vent_humid_base", 0.075, 0.03, (0.14, -0.20, 0.72), mat=M["plastic"], decor=True)
    k.capsule_ft(b, "scene_vent_holder_arm", (0.0, 0.0, 1.10), (0.35, 0.18, 1.32), 0.012, mat=M["alu"], decor=True)
    insp = bezier((0.17, -0.10, 1.02), (0.45, -0.10, 1.10), (0.50, 0.15, 1.45), (0.35, 0.18, 1.33), 12)
    exp = bezier((0.17, 0.10, 1.02), (0.35, 0.25, 0.90), (0.48, 0.32, 1.20), (0.35, 0.18, 1.33), 12)
    k.polyline(b, "scene_vent_circuit_insp", insp, 0.011, mat=M["hose_blue"])
    k.polyline(b, "scene_vent_circuit_exp", exp, 0.011, mat=M["hose_clear"])
    k.box(b, "scene_vent_ypiece", (0.03, 0.02, 0.02), (0.35, 0.18, 1.30), mat=M["plastic"], decor=True)


def us_machine(k: Kit, M: dict) -> None:
    ux, uy = L.US_MACHINE_XY
    yaw = L.US_YAW_DEG   # screen faces the bed side / foot so it reads from the hero and bedside cameras
    b = k.body("scene_us_machine", pos=(ux, uy, 0), quat=yaw_quat(yaw), mass=L.MASSES_KG["scene_us_machine"],
               size_full=(0.55, 0.5, 1.6))
    k.box(b, "scene_us_base", (0.25, 0.22, 0.10), (-0.02, 0, 0.17), mat=M["plastic"])
    for i, (bx, by) in enumerate(((-0.22, -0.18), (-0.22, 0.18), (0.18, -0.18), (0.18, 0.18))):
        k.cyl(b, f"scene_us_caster_{i}", 0.04, 0.018, (bx, by, 0.04), axis_quat((1, 0, 0), 90), mat=M["rubber"])
    k.box(b, "scene_us_column", (0.08, 0.10, 0.30), (-0.06, 0, 0.56), mat=M["plastic_grey"])
    k.box(b, "scene_us_console", (0.20, 0.25, 0.04), (0.04, 0, 0.90), axis_quat((0, 1, 0), 10), mat=M["plastic"])
    k.box(b, "scene_us_keyboard", (0.10, 0.18, 0.004), (0.07, 0, 0.94), axis_quat((0, 1, 0), 10), mat=M["plastic_dark"],
          decor=True)
    k.sphere(b, "scene_us_trackball", 0.022, (0.12, 0.0, 0.93), mat=M["plastic_dark"], decor=True)
    for i in range(6):
        k.cyl(b, f"scene_us_knob_{i}", 0.012, 0.008, (0.01, -0.15 + 0.06 * i, 0.955), mat=M["plastic_grey"],
              decor=True)
    k.capsule_ft(b, "scene_us_handle", (0.25, -0.20, 0.95), (0.25, 0.20, 0.95), 0.014, mat=M["chrome"], decor=True)
    # Probe holders + a decorative transducer with its cable (DECORATIVE: the robot's probe is the robot stream's).
    for i, sy in enumerate((-0.27, 0.27)):
        k.box(b, f"scene_us_probe_cup_{i}", (0.03, 0.025, 0.05), (0.02, sy, 0.90), mat=M["plastic_grey"], decor=True)
    k.box(b, "scene_us_probe_parked", (0.012, 0.03, 0.06), (0.02, 0.27, 0.95), mat=M["plastic_dark"], decor=True)
    k.polyline(b, "scene_us_probe_cable", bezier((0.02, 0.27, 1.01), (0.05, 0.40, 1.10), (0.0, 0.36, 0.55),
                                                 (-0.10, 0.12, 0.40), 10), 0.006, mat=M["plastic_dark"])
    # Articulated screen arm + screen at z = 1.45 (contract), material `scene_us_screen` (decorative image).
    k.cyl_ft(b, "scene_us_screen_post", (-0.10, 0, 0.92), (-0.10, 0, 1.30), 0.02, mat=M["alu"], decor=True)
    k.box(b, "scene_us_screen_housing", (0.025, 0.23, 0.17), (-0.06, 0, L.US_SCREEN_Z), axis_quat((0, 1, 0), -8),
          mat=M["plastic_dark"])
    mesh = k.quad_mesh("us_screen", 0.42, 0.315)
    k.quad(b, "scene_us_screen_glass", mesh, (-0.032, 0, L.US_SCREEN_Z),
           qmul(axis_quat((0, 1, 0), -8), _quad_upright(Q_FACE_PX, 90)), M["us_screen"])
    # Gel warmer
    k.cyl(b, "scene_us_gel_warmer", 0.035, 0.06, (0.0, -0.27, 1.0), mat=M["plastic"], decor=True)


def overhead_light(k: Kit, M: dict) -> None:
    ox, oy, oz = L.OVERHEAD_LIGHT_POS
    H = L.ROOM_H
    b = k.body("scene_overhead_light", pos=(ox, oy, oz), mass=L.MASSES_KG["scene_overhead_light"],
               size_full=(0.6, 0.6, 0.3))
    k.cyl(b, "scene_ohl_ceiling_plate", 0.12, 0.01, (0, 0, H - oz - 0.01), mat=M["plastic"], decor=True)
    k.cyl_ft(b, "scene_ohl_drop", (0, 0, H - oz - 0.02), (0, 0, 0.06), 0.03, mat=M["plastic"])
    k.cyl(b, "scene_ohl_head", 0.27, 0.035, (0, 0, 0.02), mat=M["plastic"])
    k.cyl(b, "scene_ohl_rim", 0.28, 0.008, (0, 0, -0.012), mat=M["alu"], decor=True)
    k.cyl(b, "scene_ohl_lens", 0.24, 0.003, (0, 0, -0.018), mat=M["lamp"], decor=True)
    k.capsule_ft(b, "scene_ohl_handle", (-0.06, 0.0, -0.03), (0.06, 0.0, -0.03), 0.015, mat=M["plastic_grey"],
                 decor=True)


def crash_cart(k: Kit, M: dict) -> None:
    b = k.body("scene_crash_cart", pos=(-2.10, -1.40, 0), quat=yaw_quat(0), mass=L.MASSES_KG["scene_crash_cart"],
               size_full=(0.55, 0.65, 1.05))
    k.box(b, "scene_crash_body", (0.26, 0.30, 0.43), (0, 0, 0.53), mat=M["red"])
    k.box(b, "scene_crash_top", (0.28, 0.32, 0.02), (0, 0, 0.98), mat=M["plastic_dark"])
    for i in range(5):
        z = 0.22 + i * 0.15
        k.box(b, f"scene_crash_drawer_gap_{i}", (0.002, 0.301, 0.003), (0.261, 0, z + 0.07), mat=M["plastic_dark"],
              decor=True)
        k.box(b, f"scene_crash_pull_{i}", (0.006, 0.20, 0.007), (0.265, 0, z + 0.03), mat=M["plastic_dark"], decor=True)
    for i, (cx, cy) in enumerate(((-0.2, -0.24), (-0.2, 0.24), (0.2, -0.24), (0.2, 0.24))):
        k.cyl(b, f"scene_crash_caster_{i}", 0.045, 0.018, (cx, cy, 0.045), axis_quat((1, 0, 0), 90), mat=M["rubber"])
    # Defibrillator on top (dark housing, small screen), and an O2 cylinder on the side.
    k.box(b, "scene_defib", (0.13, 0.17, 0.08), (0.0, 0.05, 1.08), mat=M["plastic_dark"])
    k.box(b, "scene_defib_screen", (0.002, 0.09, 0.05), (0.131, 0.05, 1.10), mat=M["vent_screen"], decor=True)
    k.box(b, "scene_defib_paddle_l", (0.04, 0.05, 0.03), (0.08, -0.18, 1.03), mat=M["plastic_grey"], decor=True)
    k.cyl(b, "scene_crash_o2_cyl", 0.05, 0.30, (0.0, -0.36, 0.50), mat=M["o2"], decor=True)
    k.cyl(b, "scene_crash_o2_valve", 0.02, 0.04, (0.0, -0.36, 0.84), mat=M["chrome"], decor=True)
    k.box(b, "scene_crash_board", (0.01, 0.25, 0.30), (-0.27, 0, 0.75), mat=M["plastic"], decor=True)


# ====================================================================================== lights
def lights(k: Kit, M: dict, variant: str) -> None:
    w = k.spec.worldbody
    ox, oy, oz = L.OVERHEAD_LIGHT_POS
    # Key: exam light, a soft spot straight down over the abdomen; casts the main shadows.
    key = w.add_light(name="scene_light_overhead", pos=[ox, oy, oz - 0.03], dir=[0, 0, -1], type=LT.mjLIGHT_SPOT,
                      castshadow=True, cutoff=75.0, exponent=14.0, diffuse=[0.80, 0.78, 0.74],
                      specular=[0.35, 0.35, 0.33], ambient=[0.0, 0.0, 0.0], attenuation=[1.0, 0.0, 0.0])
    key.bulbradius = 0.18
    if variant == "empty":
        w.add_light(name="scene_light_fill", pos=[0, 0, 3.0], dir=[0.2, 0.3, -1.0], type=LT.mjLIGHT_DIRECTIONAL,
                    castshadow=False, diffuse=[0.35, 0.35, 0.37], specular=[0.1, 0.1, 0.1])
        return
    # Window fill: cool night light coming in through the window from +X.
    w.add_light(name="scene_light_window", pos=[L.ROOM_X + 0.8, 0.6, 2.4], dir=[-1.0, -0.25, -0.55],
                type=LT.mjLIGHT_DIRECTIONAL, castshadow=True, diffuse=[0.16, 0.20, 0.30], specular=[0.05, 0.06, 0.09],
                ambient=[0.05, 0.055, 0.07])
    # Monitor glow: small cyan-green point light just in front of the monitor screen.
    mx, my, mz = L.MONITOR_POS
    w.add_light(name="scene_light_monitor", pos=[mx + 0.18, my - 0.04, mz], dir=[1, 0, -0.2], type=LT.mjLIGHT_SPOT,
                castshadow=False, cutoff=80.0, exponent=2.0, diffuse=[0.10, 0.22, 0.20], specular=[0.0, 0.0, 0.0],
                attenuation=[0.3, 0.0, 2.0])
    # Headwall downlight (dimmed reading light), corridor spill through the door, ultrasound screen glow.
    w.add_light(name="scene_light_headwall", pos=[-L.ROOM_X + 0.15, 0, 1.90], dir=[0.5, 0, -1.0], type=LT.mjLIGHT_SPOT,
                castshadow=False, cutoff=70.0, exponent=4.0, diffuse=[0.22, 0.20, 0.17], specular=[0.05, 0.05, 0.05],
                attenuation=[0.6, 0.0, 0.4])
    w.add_light(name="scene_light_corridor", pos=[1.9, -L.ROOM_Y - 0.9, 2.6], dir=[0, 0.3, -1.0], type=LT.mjLIGHT_SPOT,
                castshadow=False, cutoff=75.0, exponent=2.0, diffuse=[0.55, 0.50, 0.40], specular=[0.1, 0.1, 0.1],
                attenuation=[0.5, 0.0, 0.25])
    # Two dimmed ceiling troffers (night setting) give the room its soft ambient level.
    for i, (cx, cy) in enumerate(((-1.2, 1.2), (1.2, -1.2))):
        w.add_light(name=f"scene_light_troffer_{i}", pos=[cx, cy, L.ROOM_H - 0.05], dir=[0, 0, -1],
                    type=LT.mjLIGHT_SPOT, castshadow=False, cutoff=88.0, exponent=1.0, diffuse=[0.26, 0.27, 0.28],
                    specular=[0.03, 0.03, 0.03], ambient=[0.07, 0.07, 0.075], attenuation=[0.7, 0.0, 0.05])
    ux, uy = L.US_MACHINE_XY
    w.add_light(name="scene_light_us_screen", pos=[ux - 0.2, uy + 0.25, L.US_SCREEN_Z], dir=[-0.7, 0.8, -0.3],
                type=LT.mjLIGHT_SPOT, castshadow=False, cutoff=80.0, exponent=2.0, diffuse=[0.07, 0.08, 0.10],
                specular=[0, 0, 0], attenuation=[0.4, 0.0, 2.0])


# ====================================================================================== sites
def sites(k: Kit, variant: str) -> None:
    names = L.EMPTY_SITES if variant == "empty" else tuple(L.SITE_POSES)
    for nm in names:
        pos, quat = L.SITE_POSES[nm]
        k.spec.worldbody.add_site(name=nm, pos=list(pos), quat=list(quat), size=[0.01, 0, 0], group=5)


# ====================================================================================== cameras
CAMERA_POSES = {
    # name: (pos, look-at target, fovy deg)
    "cam_hero": ((1.78, -0.78, 1.62), (-0.10, -0.18, 0.90), 50.0),        # 3/4 from foot-left (robot side)
    "cam_bedside": ((0.55, -1.75, 0.98), (-0.15, -0.05, 0.92), 55.0),     # low, robot side
    "cam_top": ((-0.05, -0.62, 2.72), (-0.05, -0.30, 0.0), 75.0),          # overhead
    "cam_door": ((2.15, -2.05, 1.70), (-0.40, 0.0, 0.85), 58.0),          # nurse entry view
    "cam_monitor": ((-1.55, 1.12, 2.02), (0.15, -0.66, 0.95), 58.0),      # behind the monitor toward the robot
    "cam_wide": ((2.40, 1.05, 2.55), (-0.90, -0.55, 0.60), 75.0),         # corner establishing shot
}
EMPTY_CAMERAS = ("cam_hero", "cam_top")


def cameras(k: Kit, variant: str) -> None:
    names = EMPTY_CAMERAS if variant == "empty" else tuple(CAMERA_POSES)
    for nm in names:
        pos, tgt, fovy = CAMERA_POSES[nm]
        k.spec.worldbody.add_camera(name=nm, pos=list(pos), quat=look_at_quat(pos, tgt), fovy=fovy)


# ====================================================================================== visual
def visual(spec: mujoco.MjSpec, variant: str) -> None:
    v = spec.visual
    v.global_.offwidth = 1920
    v.global_.offheight = 1080
    v.quality.shadowsize = 4096
    v.quality.offsamples = 8
    v.headlight.ambient = [0.15, 0.15, 0.16]
    v.headlight.diffuse = [0.12, 0.12, 0.12]
    v.headlight.specular = [0.0, 0.0, 0.0]
    v.map.znear = 0.002
    v.map.zfar = 50.0
    v.map.shadowclip = 2.5
    v.map.haze = 0.08
    v.rgba.haze = [0.06, 0.07, 0.10, 1.0]
    # Night skybox (visible only through the window gaps / in the empty variant).
    sky = spec.add_texture(name="scene_tex_skybox", type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
                           builtin=mujoco.mjtBuiltin.mjBUILTIN_GRADIENT, width=512, height=3072)
    sky.rgb1 = [0.10, 0.13, 0.22] if variant == "icu_bay" else [0.32, 0.36, 0.42]
    sky.rgb2 = [0.0, 0.0, 0.02]


def build_icu_bay(spec: mujoco.MjSpec) -> Kit:
    k = Kit(spec)
    M = materials(k)
    room(k, M)
    window(k, M)
    door(k, M)
    bed(k, M)
    robot_cart(k, M)
    chair(k, M)
    sink(k, M)
    bins(k, M)
    curtains(k, M)
    counter(k, M)
    bedside(k, M)
    clock(k, M)
    gas_panel(k, M)
    iv_pole(k, M)
    monitor(k, M)
    ventilator(k, M)
    us_machine(k, M)
    overhead_light(k, M)
    crash_cart(k, M)
    sites(k, "icu_bay")
    lights(k, M, "icu_bay")
    cameras(k, "icu_bay")
    visual(spec, "icu_bay")
    return k


def build_empty(spec: mujoco.MjSpec) -> Kit:
    k = Kit(spec)
    floor = k.material("floor_grid", rgba=(1, 1, 1, 1), specular=0.3, shininess=0.3, reflectance=0.12)
    t = spec.add_texture(name="scene_tex_floor_grid", type=mujoco.mjtTexture.mjTEXTURE_2D,
                         builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER, width=512, height=512)
    t.rgb1 = [0.30, 0.32, 0.35]
    t.rgb2 = [0.24, 0.26, 0.29]
    t.mark = mujoco.mjtMark.mjMARK_EDGE
    t.markrgb = [0.55, 0.58, 0.62]
    spec.materials[-1].textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = "scene_tex_floor_grid"
    spec.materials[-1].texrepeat = [2, 2]
    spec.materials[-1].texuniform = True
    k._geom(spec.worldbody, "scene_floor", mujoco.mjtGeom.mjGEOM_PLANE, (3.0, 3.0, 0.05), (0, 0, 0), Q_UP, floor,
            None, False, None)
    sites(k, "empty")
    lights(k, {}, "empty")
    cameras(k, "empty")
    visual(spec, "empty")
    return k
