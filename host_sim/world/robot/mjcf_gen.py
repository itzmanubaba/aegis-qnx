"""Generate the torque-variant MJCF files (contract v2 §2.2, §2.3).

gen3: the vendored, unmodified Menagerie ``third_party/menagerie/kinova_gen3/gen3.xml`` is transformed:
  * every ``<position>`` servo is removed and replaced by ``<motor gear="1" ctrllimited="true"
    ctrlrange="±tau_max">`` named ``act_1..act_7`` (REALISM1-04: the shield's torque is a torque);
  * every joint gets ``limited="true"`` with the mechanical hard-stop range ``q_hard`` (Menagerie range
    for joints 2/4/6, a SIMULATED ±2.90 stop for the continuous joints) and a stiff ``solreflimit`` so the
    unprotected twin genuinely hits a stop (no teleports);
  * damping / frictionloss / armature of the §2.2 table (design values) are set per joint;
  * a project-authored ultrasound probe body (0.25 kg) is attached at Menagerie ``pinch_site`` with sites
    ``probe_tip`` / ``ft_site`` / ``payload_site``, a ``payload`` body (mass 0 by default), camera
    ``cam_tool`` and ``<force>``/``<torque>`` sensors at ``ft_site`` (REALISM3-02);
  * the Menagerie keyframes (whose joint_3 = pi lies outside the simulated stop) are replaced by ``home``.

planar2: the legacy 2-DOF pendulum of ``host_sim/plant.py`` with the same link lengths, masses and
armature (so legacy behaviour is preserved), but with real MuJoCo joint-limit hard stops at
``q_limit ± 0.45`` instead of a qpos teleport, and actuators saturated at the 18/14 Nm rating
(REALISM1-02).
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
GEN3_SRC = REPO / "third_party" / "menagerie" / "kinova_gen3" / "gen3.xml"

# ---------------------------------------------------------------- contract §2.2 joint table (Gen3)
GEN3 = dict(
    joint_names=[f"joint_{i}" for i in range(1, 8)],
    q_min=[-2.60, -2.00, -2.60, -2.30, -2.60, -1.90, -2.60],
    q_max=[2.60, 2.00, 2.60, 2.30, 2.60, 1.90, 2.60],
    q_hard=[2.90, 2.24, 2.90, 2.57, 2.90, 2.09, 2.90],
    limit_kind=["sim", "menagerie", "sim", "menagerie", "sim", "menagerie", "sim"],
    dq_max=[1.39, 1.39, 1.39, 1.39, 1.22, 1.22, 1.22],
    tau_max=[105.0, 105.0, 105.0, 105.0, 52.0, 52.0, 52.0],
    tau_cont=[39.0, 39.0, 39.0, 39.0, 9.0, 9.0, 9.0],
    armature=[0.1] * 7,
    damping=[0.5, 0.5, 0.5, 0.5, 0.3, 0.3, 0.3],
    frictionloss=[0.3, 0.3, 0.3, 0.3, 0.2, 0.2, 0.2],
)
SOLREF_LIMIT = "0.005 1"  # stiff mechanical stop (design value)

# Probe (project-authored; contract §2.3): linear ultrasound probe, 0.065 x 0.022 x 0.14 m, 0.25 kg.
PROBE = dict(mass=0.25, size=(0.065, 0.022, 0.14), face_t=0.003)
PROBE_COM = (0.0, 0.0, 0.07)
PAYLOAD_SITE = (0.0, 0.020, 0.060)


def probe_inertia():
    m = PROBE["mass"]
    a, b, c = PROBE["size"]
    return (m / 12 * (b * b + c * c), m / 12 * (a * a + c * c), m / 12 * (a * a + b * b))


def _fmt(v) -> str:
    return " ".join(f"{float(x):.9g}" for x in v)


def _probe_body() -> ET.Element:
    hx, hy, hz = (s / 2 for s in PROBE["size"])
    t = PROBE["face_t"]
    body = ET.Element("body", name="probe", pos="0 0 -0.061525", quat="0 1 0 0")
    ixx, iyy, izz = probe_inertia()
    ET.SubElement(body, "inertial", pos=_fmt(PROBE_COM), mass=f"{PROBE['mass']}",
                  diaginertia=_fmt((ixx, iyy, izz)))
    # housing (collides; visible) -- density 0: the body inertial above is authoritative
    ET.SubElement(body, "geom", name="probe_housing", type="box", size=_fmt((hx, hy, hz - t / 2)),
                  pos=_fmt((0, 0, hz - t / 2)), material="probe_shell", group="2", mass="0",
                  contype="1", conaffinity="1")
    # acoustic face (the contact surface; gel friction 0.4)
    ET.SubElement(body, "geom", name="probe_face", type="box", size=_fmt((hx, hy, t / 2)),
                  pos=_fmt((0, 0, 2 * hz - t / 2)), material="probe_face", group="2", mass="0",
                  friction="0.4 0.005 0.0001", contype="1", conaffinity="1")
    # cable stub (visual only)
    ET.SubElement(body, "geom", name="probe_cable", type="capsule", size="0.004",
                  fromto=_fmt((0, -hy, 0.025, 0, -hy - 0.045, 0.005)), material="probe_cable",
                  group="2", mass="0", contype="0", conaffinity="0")
    ET.SubElement(body, "site", name="probe_tip", pos=_fmt((0, 0, 2 * hz)), size="0.004",
                  rgba="0.1 0.8 0.3 1", group="4")
    ET.SubElement(body, "site", name="ft_site", pos="0 0 0", size="0.004", rgba="0.9 0.6 0.1 1", group="4")
    ET.SubElement(body, "site", name="payload_site", pos=_fmt(PAYLOAD_SITE), size="0.004",
                  rgba="0.6 0.2 0.9 1", group="4")
    ET.SubElement(body, "camera", name="cam_tool", pos=_fmt((0, -0.035, 0.03)), quat="0 1 0 0", fovy="60")
    pay = ET.SubElement(body, "body", name="payload", pos=_fmt(PAYLOAD_SITE))
    ET.SubElement(pay, "inertial", pos="0 0 0", mass="0", diaginertia="0 0 0")
    return body


def _probe_assets(asset: ET.Element) -> None:
    ET.SubElement(asset, "material", name="probe_shell", rgba="0.86 0.88 0.90 1", specular="0.4",
                  shininess="0.6", reflectance="0.05")
    ET.SubElement(asset, "material", name="probe_face", rgba="0.10 0.12 0.14 1", specular="0.2",
                  shininess="0.3")
    ET.SubElement(asset, "material", name="probe_cable", rgba="0.15 0.15 0.17 1")


def _sensors(root: ET.Element) -> None:
    sen = ET.SubElement(root, "sensor")
    ET.SubElement(sen, "force", name="ft_force", site="ft_site")
    ET.SubElement(sen, "torque", name="ft_torque", site="ft_site")


def gen3_xml(out_path: Path, home_q=None) -> str:
    tree = ET.parse(GEN3_SRC)
    root = tree.getroot()
    root.set("model", "aegis_gen3_torque")
    comp = root.find("compiler")
    meshdir = os.path.relpath(GEN3_SRC.parent / "assets", out_path.parent)
    comp.set("meshdir", meshdir)
    opt = root.find("option")
    opt.set("timestep", "0.001")
    # defaults: drop the position-servo classes
    dflt = root.find("default")
    for d in list(dflt.findall("default")):
        if d.get("class") in ("large_actuator", "small_actuator"):
            dflt.remove(d)
    # joints
    G = GEN3
    for j in root.find("worldbody").iter("joint"):
        i = G["joint_names"].index(j.get("name"))
        h = G["q_hard"][i]
        j.set("range", _fmt((-h, h)))
        j.set("limited", "true")
        j.set("solreflimit", SOLREF_LIMIT)
        j.set("armature", f"{G['armature'][i]:g}")
        j.set("damping", f"{G['damping'][i]:g}")
        j.set("frictionloss", f"{G['frictionloss'][i]:g}")
    # probe at pinch_site of the bracelet
    brace = next(b for b in root.iter("body") if b.get("name") == "bracelet_link")
    pinch = next(s for s in brace.findall("site") if s.get("name") == "pinch_site")
    assert pinch.get("pos") == "0 0 -0.061525" and pinch.get("quat") == "0 1 0 0", "pinch_site moved upstream"
    brace.append(_probe_body())
    _probe_assets(root.find("asset"))
    # actuators
    act = root.find("actuator")
    for a in list(act):
        act.remove(a)
    for i, jn in enumerate(G["joint_names"]):
        t = G["tau_max"][i]
        ET.SubElement(act, "motor", name=f"act_{i + 1}", joint=jn, gear="1", ctrllimited="true",
                      ctrlrange=_fmt((-t, t)))
    # The Menagerie base_link and shoulder_link collision meshes interpenetrate by ~12 mm at every q.
    # base_link is static (welded to the world), so MuJoCo's parent filter does not exclude the pair and
    # the arm would carry a permanent spurious contact force; exclude it explicitly.
    con = ET.SubElement(root, "contact")
    ET.SubElement(con, "exclude", body1="base_link", body2="shoulder_link")
    _sensors(root)
    kf = root.find("keyframe")
    if kf is not None:
        root.remove(kf)
    if home_q is not None:
        kf = ET.SubElement(root, "keyframe")
        ET.SubElement(kf, "key", name="home", qpos=_fmt(home_q))
    ET.indent(tree, "  ")
    header = ("<!-- GENERATED by `python -m world.robot.build --robot gen3` from the vendored, unmodified\n"
              "     MuJoCo Menagerie kinova_gen3/gen3.xml (commit c78175e250ba36b0c131b8886bdce64eb77bb22a,\n"
              "     BSD-3-Clause, Copyright (c) 2018, Kinova inc.). Changes: torque motors, hard stops\n"
              "     (joints 1/3/5/7 stops are SIMULATED), damping/frictionloss (design values), and a\n"
              "     project-authored ultrasound probe, payload body, F/T sensors and tool camera.\n"
              "     SIMULATION MODEL. Do not edit by hand. -->\n")
    txt = header + ET.tostring(root, encoding="unicode") + "\n"
    out_path.write_text(txt)
    return txt


# ---------------------------------------------------------------- planar2 (legacy 2-DOF pendulum)
P2_Q_MIN = [-2.2, -2.0]
P2_Q_MAX = [2.2, 2.0]
P2_HARD_EXTRA = 0.45
P2_DQ_MAX = [3.5, 3.5]
P2_TAU_MAX = [18.0, 14.0]
P2_DAMPING = [0.20, 0.15]
P2_INERTIA_MODEL = [0.45, 0.25]
P2_GRAVITY_MODEL = [2.5, 1.2]


def planar2_dims():
    """Exactly the masses/armature solved in host_sim/plant.py MuJoCoArm (legacy behaviour preserved)."""
    g = 9.81
    l1, c1, c2, l2 = 0.30, 0.15, 0.30, 0.6
    m2 = P2_GRAVITY_MODEL[1] / (g * c2)
    m1 = max(0.01, (P2_GRAVITY_MODEL[0] - m2 * g * (l1 + c2)) / (g * c1))
    arm1 = max(0.0, P2_INERTIA_MODEL[1] - m2 * c2 * c2)
    arm0 = max(0.0, P2_INERTIA_MODEL[0] - m1 * c1 * c1 - m2 * (l1 * l1 + c2 * c2 + 2 * l1 * c2))
    return dict(l1=l1, l2=l2, c1=c1, c2=c2, m1=m1, m2=m2, arm0=arm0, arm1=arm1)


def planar2_xml(out_path: Path, home_q=None) -> str:
    d = planar2_dims()
    h0 = [P2_Q_MIN[0] - P2_HARD_EXTRA, P2_Q_MAX[0] + P2_HARD_EXTRA]
    h1 = [P2_Q_MIN[1] - P2_HARD_EXTRA, P2_Q_MAX[1] + P2_HARD_EXTRA]
    key = f'\n  <keyframe>\n    <key name="home" qpos="{_fmt(home_q)}"/>\n  </keyframe>' if home_q is not None else ""
    # Link inertia: the legacy plant used a 1e-5 point mass at the COM plus 1e-4 kg capsules; here the
    # point mass is the link's inertial directly (capsule geoms are massless visuals/colliders).
    txt = f"""<!-- GENERATED by `python -m world.robot.build --robot planar2`. Legacy AEGIS 2-DOF pendulum
     (host_sim/plant.py) with real MuJoCo hard stops at q_limit +- {P2_HARD_EXTRA} rad and actuators
     saturated at the 18/14 Nm rating. Masses and armature were SOLVED so the plant matches the v1 barrier
     model at q1 = 0 (REALISM1-03); robot_params.json.verification reports the measured mismatch.
     SIMULATION MODEL. Do not edit by hand. -->
<mujoco model="aegis_planar2">
  <compiler angle="radian"/>
  <option timestep="0.001" integrator="implicitfast"/>
  <asset>
    <material name="link" rgba="0.75 0.77 0.80 1" specular="0.4"/>
    <material name="probe_shell" rgba="0.86 0.88 0.90 1"/>
  </asset>
  <worldbody>
    <body name="base_link">
      <inertial pos="0 0 0" mass="1" diaginertia="0.001 0.001 0.001"/>
      <geom name="base_geom" type="cylinder" size="0.05 0.03" quat="0.70710678 0.70710678 0 0" material="link" contype="0" conaffinity="0"/>
      <body name="link1" pos="0 0 0">
        <joint name="joint_1" type="hinge" axis="0 1 0" damping="{P2_DAMPING[0]}" armature="{d['arm0']:.12g}" limited="true" range="{_fmt(h0)}" solreflimit="{SOLREF_LIMIT}"/>
        <inertial pos="0 0 -{d['c1']}" mass="{d['m1']:.12g}" diaginertia="1e-05 1e-05 1e-05"/>
        <geom name="link1_geom" type="capsule" fromto="0 0 0 0 0 -{d['l1']}" size="0.03" material="link" mass="0"/>
        <body name="link2" pos="0 0 -{d['l1']}">
          <joint name="joint_2" type="hinge" axis="0 1 0" damping="{P2_DAMPING[1]}" armature="{d['arm1']:.12g}" limited="true" range="{_fmt(h1)}" solreflimit="{SOLREF_LIMIT}"/>
          <inertial pos="0 0 -{d['c2']}" mass="{d['m2']:.12g}" diaginertia="1e-05 1e-05 1e-05"/>
          <geom name="link2_geom" type="capsule" fromto="0 0 0 0 0 -{d['l2']}" size="0.025" material="link" mass="0"/>
          <body name="probe" pos="0 0 -{d['l2']}" quat="0 1 0 0">
            <inertial pos="0 0 0" mass="0" diaginertia="0 0 0"/>
            <site name="probe_tip" pos="0 0 0.02" size="0.006" rgba="0.1 0.8 0.3 1" group="4"/>
            <site name="ft_site" pos="0 0 0" size="0.004" group="4"/>
            <site name="payload_site" pos="0 0 0.01" size="0.004" group="4"/>
            <geom name="probe_face" type="sphere" size="0.02" pos="0 0 0" material="probe_shell" mass="0"/>
            <camera name="cam_tool" pos="0 0 0.03" quat="0 1 0 0" fovy="60"/>
            <body name="payload" pos="0 0 0.01">
              <inertial pos="0 0 0" mass="0" diaginertia="0 0 0"/>
            </body>
          </body>
        </body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <motor name="act_1" joint="joint_1" gear="1" ctrllimited="true" ctrlrange="{_fmt((-P2_TAU_MAX[0], P2_TAU_MAX[0]))}"/>
    <motor name="act_2" joint="joint_2" gear="1" ctrllimited="true" ctrlrange="{_fmt((-P2_TAU_MAX[1], P2_TAU_MAX[1]))}"/>
  </actuator>
  <sensor>
    <force name="ft_force" site="ft_site"/>
    <torque name="ft_torque" site="ft_site"/>
  </sensor>{key}
</mujoco>
"""
    out_path.write_text(txt)
    return txt


__all__ = ["GEN3", "gen3_xml", "planar2_xml", "planar2_dims", "PROBE", "probe_inertia"]
