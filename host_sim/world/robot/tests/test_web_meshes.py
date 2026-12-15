"""Decimated web GLBs exist, match their manifest hashes, and are in the MuJoCo body frame
(their bounding box matches the body's visual geometry within the measured decimation error)."""
import hashlib
import json

import numpy as np

from _util import HOST_SIM

WEB = HOST_SIM / "world" / "robot" / "gen3" / "web"


def test_manifest_hashes_and_bounds():
    import mujoco
    import trimesh

    from world.robot import load_robot
    from world.robot.web_meshes import body_visual_mesh

    man = json.loads((WEB / "manifest.json").read_text())
    spec = load_robot("gen3")
    assert man["digest"] == spec.params["digest"]
    m = spec.model()
    assert len(man["bodies"]) == 9
    for b, e in man["bodies"].items():
        glb = WEB / e["file"]
        assert hashlib.sha256(glb.read_bytes()).hexdigest() == e["sha256"], b
        assert e["faces"] <= 4000 and e["max_dev_m"] < 0.006
        mesh = trimesh.load(glb, force="mesh")
        V, _, _ = body_visual_mesh(m, mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, b))
        lo, hi = V.min(0), V.max(0)
        assert np.allclose(mesh.bounds[0], lo, atol=e["max_dev_m"] + 1e-4), b
        assert np.allclose(mesh.bounds[1], hi, atol=e["max_dev_m"] + 1e-4), b
