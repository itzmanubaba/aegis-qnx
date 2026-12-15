# Requests from the campaign stream

Owner: campaign (`host_sim/campaign/**`, `host_sim/tests/test_campaign*.py`, `host_sim/tests/test_blackbox*.py`).
These are changes in files the campaign stream does not own.

## To harden (root Makefile, .gitignore, lint)

1. **`.gitignore`: add `host_sim/runs/`.** Contract §5.5 says run dirs are gitignored, but the root
   `.gitignore` on `mega-cook` does not list `host_sim/runs/`. `campaign.run` writes recorded example trials and
   the fullstack per-trial logs there (mode 0700).
2. **Makefile targets (§6.1)**:
   ```make
   campaign:
   	cd host_sim && flock -s /tmp/aegis-evidence.lock $(PY) -m campaign.run
   campaign-fullstack:
   	cd host_sim && flock -s /tmp/aegis-evidence.lock flock /tmp/aegis-net.lock $(PY) -m campaign.run --mode fullstack --trials 192 --parallel 12
   blackbox:
   	cd host_sim && $(PY) -m campaign.blackbox --run-dir $(RUN)
   counterfactual:
   	cd host_sim && $(PY) -m campaign.counterfactual --run-dir $(RUN)
   ```
   `campaign.run` takes the shared evidence lock itself (`fcntl.LOCK_SH` on `/tmp/aegis-evidence.lock`,
   override with `AEGIS_EVIDENCE_LOCK`), so the outer `flock -s` is belt and braces.
3. **`make setup`** must install `requirements.d/campaign.txt` (`matplotlib`). It is installed in the shared venv
   already (`matplotlib 3.11.2`).
4. **Fullstack mode needs `sudo -n unshare` and `sudo -n` for nothing else.** Unprivileged user namespaces are
   blocked on this host (`apparmor_restrict_unprivileged_userns=1`), so each trial runs
   `sudo -n unshare -nmpf --mount-proc sh -c 'mount tmpfs /dev/shm; ip link set lo up; exec setpriv --reuid=$UID ...'`.
   Only the namespace setup is root; the stack and plant run as the invoking user. If the integrator prefers no
   sudo at all: `shared/protocol.h` could take the SHM name from `AEGIS_SHM_NAME` (qnx-core owns it), after which
   parallel stacks only need distinct `AEGIS_UDP_PORT` values and no namespaces.

## To qnx-core (findings measured by this campaign, details in docs/mega/reports/campaign.md)

5. **L-16 / CBF1-01:** the v1 barrier gets *worse* when its latency budget `-L` is raised: with a rogue push and
   2 ms real delay it holds at L = 5/20/40 ms and crosses the software limit at L >= 50 ms (worst -0.091 rad at
   L = 80 ms, same number as CBF1-01). `aegis_cbf_feasible()` still reports feasible. The envelope table in the
   campaign summary (`summary.json` -> `envelope`) is the measured replacement for the README envelope claim.
6. **REALISM1-01:** an undeclared payload breaks the barrier (0.5 kg: occasional crossings; 1.0-1.5 kg: most
   trials cross, some hit the mechanical stop). The v2 shield needs payload in the model or a robust margin.
7. **L-02:** a NaN/frozen/spiked encoder on one joint usually leaves the v1 controller in NOMINAL (no detection).
8. **L-10 / CBF1-02:** ESTOP, WATCHDOG and NaN-torque stops do not hold the arm; it drifts under gravity after
   braking (drift > 0.05 rad after 0.25 s in nearly every such trial).
9. The coupled "toward nearest limit" rogue push (joints driven in opposite directions) crosses the software limit
   in some trials even at the shipped L = 5 ms / 2 ms delay / no payload: the per-joint barrier ignores inertial
   coupling (L-16).

## To ui-back / ui-front / demo

10. `RUN/blackbox.json` (schema `aegis.blackbox.v1`) is written by `python -m campaign.blackbox --run-dir RUN`.
    Nodes carry `evidence` (`events.jsonl:<line>` or `plantlog/plantlog_00000.npz:t=<sim_t>`), plus `twin` and
    `harm` on outcome nodes; `gaps` lists every chain link that had no evidence. `counterfactual.json` carries
    `"label": "COUNTERFACTUAL (re-simulated without shield)"`.
11. Campaign figures are PNGs under `codelab/evidence/campaign/<run_id>/plots/` with the simulation label burned
    into every figure footer.
