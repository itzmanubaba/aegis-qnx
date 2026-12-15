"""
plantd against qnx-core's v2 LINUX MOCK TARGET (mock_resmgr2 + aegis_primary + aegis_shadow; NOT QNX), with the
§10.3 TEST-DOUBLE policy server and providers. Binds UDP ports and starts processes: run ONLY under
`flock /tmp/aegis-net.lock`.

    python -m world.scenarios.testing.run_mock_v2 --mock-bin <dir with the 3 binaries> --out DIR \\
        [--duration 30] [--port 8171] [--rogue-at 14] [--slay-at 15.0] [--scenario bedside_efast]

Timeline (sim seconds, plantd ctl / the policy double): corrupt_packets 20 @ 4 s, spoof wrong_key 50 @ 5 s,
spoof replay 30 @ 6 s, tamper 0.3 s @ 8 s, rogue_torque into_patient 3 s @ --rogue-at (policy double),
kill -9 of the primary pid from fresh status @ --slay-at (inside the rogue window). Writes status_before.json,
status_after.json, verdict.json, verdict.txt, run/ (plantd run dir) and logs/ to --out.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOST_SIM = Path(__file__).resolve().parents[3]
PROV = "world.scenarios.testing.doubles:providers"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock-bin", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration", type=float, default=30.0)
    ap.add_argument("--port", type=int, default=8171)
    ap.add_argument("--rogue-at", type=float, default=14.0)
    ap.add_argument("--slay-at", type=float, default=15.0)
    ap.add_argument("--scenario", default="bedside_efast")
    ap.add_argument("--human-start", type=float, default=20.0)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(HOST_SIM))
    from world.scenarios import wire as W
    import plant_bridge

    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    (out / "logs").mkdir(parents=True)
    tmp = Path(tempfile.mkdtemp(prefix="aegis-mockv2-"))
    kd = tmp / "keys"
    W.gen_keys(kd)
    dev = tmp / "dev" / "aegis"
    env = dict(os.environ, AEGIS_SHM_NAME=f"/aegis_state_{os.getuid()}_{os.getpid()}_{a.port}",
               AEGIS_DEV_DIR=str(dev), PYTHONWARNINGS="ignore")
    procs: list[subprocess.Popen] = []
    logs = []

    def start(cmd, name, cwd=None):
        log = open(out / "logs" / f"{name}.log", "ab")
        logs.append(log)
        p = subprocess.Popen(cmd, env=env, stdout=log, stderr=log, cwd=cwd, start_new_session=True)
        procs.append(p)
        return p

    def status():
        for _ in range(100):
            try:
                return json.loads((dev / "status").read_text())
            except (OSError, ValueError):
                time.sleep(0.02)
        return None

    def write(node, text):
        fd = os.open(dev / node, os.O_WRONLY | os.O_NONBLOCK)
        os.write(fd, text.encode())
        os.close(fd)

    import threading
    reaper_stop = threading.Event()

    def reaper():
        # reap our killed children promptly: an unreaped zombie still answers kill(pid, 0), and the controllers
        # use pid liveness, so a zombie primary would block the shadow's respawn ("another aegis_primary is
        # running") -- an artifact of this harness being the parent, not of the target
        while not reaper_stop.wait(0.02):
            for p in list(procs):
                p.poll()
    threading.Thread(target=reaper, daemon=True).start()

    mb = Path(a.mock_bin)
    timeline = []
    rc = 1
    try:
        start([str(mb / "mock_resmgr2"), "-R", "gen3", "-U"], "mock_resmgr2")
        time.sleep(0.3)
        args = ["-R", "gen3", "-k", str(kd), "-p", str(a.port), "-b", "127.0.0.1", "-c"]
        start([str(mb / "aegis_primary")] + args + ["8"], "aegis_primary")
        time.sleep(0.2)
        start([str(mb / "aegis_shadow")] + args + ["9"], "aegis_shadow")
        time.sleep(0.5)
        write("estop_reset", "RESET\n")
        time.sleep(0.05)
        write("estop_reset", "ENABLE\n")
        time.sleep(0.3)
        before = status()
        (out / "status_before.json").write_text(json.dumps(before, indent=1))
        py = sys.executable
        start([py, "-m", "world.scenarios.testing.policy_double", "--port", str(a.port + 1), "--key-dir", str(kd),
               "--robot", "gen3", "--providers", PROV, "--rogue-at", str(a.rogue_at), "--rogue-s", "3"],
              "policy_double", cwd=HOST_SIM)
        time.sleep(4.0)
        run_dir = out / "run"
        plantd = start([py, "-m", "world.scenarios.plantd", "--scenario", a.scenario, "--target",
                        f"127.0.0.1:{a.port}", "--key-dir", str(kd), "--run-dir", str(run_dir), "--policy",
                        f"127.0.0.1:{a.port + 1}", "--duration", str(a.duration), "--providers", PROV,
                        "--human-start", str(a.human_start)], "plantd", cwd=HOST_SIM)
        t_wait = time.time()
        while not (run_dir / "plant.ctl").exists():
            if time.time() - t_wait > 180 or plantd.poll() is not None:
                raise RuntimeError("plantd did not start")
            time.sleep(0.05)
        ctl = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        ctl.bind(str(tmp / "c.sock"))
        ctl.settimeout(15.0)
        rid = [0]

        def call(**req):
            rid[0] += 1
            req["req_id"] = str(rid[0])
            ctl.sendto(json.dumps(req).encode(), str(run_dir / "plant.ctl"))
            while True:
                r = json.loads(ctl.recv(65536))
                if r.get("req_id") == str(rid[0]):
                    return r

        plan = [(4.0, dict(op="inject", name="corrupt_packets", params={"count": 20})),
                (5.0, dict(op="inject", name="spoof_packets", params={"kind": "wrong_key", "count": 50})),
                (6.0, dict(op="inject", name="spoof_packets", params={"kind": "replay", "count": 30})),
                (8.0, dict(op="inject", name="tamper", params={"duration_s": 0.3})),
                (a.slay_at, "SLAY")]
        while plantd.poll() is None:
            try:
                r = call(op="stats")
            except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                if plantd.poll() is not None or not (run_dir / "plant.ctl").exists():
                    break                                   # plantd finished its --duration and closed plant.ctl
                raise
            sim_t = r["sim_t"]
            while plan and sim_t >= plan[0][0]:
                t, req = plan.pop(0)
                if req == "SLAY":
                    st = status()
                    pid = st["controller"]["primary_pid"]
                    os.kill(pid, signal.SIGKILL)
                    timeline.append({"sim_t": sim_t, "action": f"kill -9 primary pid {pid} (from fresh status)"})
                else:
                    timeline.append({"sim_t": sim_t, "request": req, "response": call(**req)})
            time.sleep(0.05)
        rc = plantd.wait(timeout=60)
        time.sleep(0.5)
        after = status()
        (out / "status_after.json").write_text(json.dumps(after, indent=1))
        v = plant_bridge.check_v2(run_dir, before, after)
        v["timeline"] = timeline
        v["target_label"] = "LINUX MOCK TARGET — NOT QNX (qnx-core v2 mock binaries)"
        (out / "verdict.json").write_text(json.dumps(v, indent=1))
        (out / "verdict.txt").write_text(plant_bridge.format_verdict(v) + "\n")
        print(plant_bridge.format_verdict(v))
        print(json.dumps(timeline, indent=1))
    finally:
        reaper_stop.set()
        for p in reversed(procs):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM if "python" in p.args[0] else signal.SIGKILL)
                except ProcessLookupError:
                    pass
        shm = env["AEGIS_SHM_NAME"]
        for d in os.listdir("/proc"):              # respawned controllers carry our unique shm name
            if d.isdigit():
                try:
                    with open(f"/proc/{d}/environ", "rb") as f:
                        if ("AEGIS_SHM_NAME=" + shm).encode() in f.read().split(b"\0"):
                            os.kill(int(d), signal.SIGKILL)
                except (OSError, PermissionError):
                    pass
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        for log in logs:
            log.close()
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            Path("/dev/shm" + env["AEGIS_SHM_NAME"]).unlink()
        except OSError:
            pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
