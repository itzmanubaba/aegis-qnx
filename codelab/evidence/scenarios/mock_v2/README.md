# plantd vs qnx-core v2 LINUX MOCK TARGET (not QNX)

One run (verdict written 2026-12-15 13:23 local time) of

    flock /tmp/aegis-net.lock python -W ignore -m world.scenarios.testing.run_mock_v2 \
        --mock-bin <qnx-core build/v2/linux-mock> --out <dir> --duration 30

from host_sim/ of mega/scenarios (run_mock_v2 with the zombie reaper). The mock binaries were built with
`make v2-host` from `git archive` of mega/qnx-core at the commit in qnx_core_commit.txt (hashes in
mock_binaries.sha256). Policy: TEST DOUBLE (contract §10.3) scripted reference policy. Robot / scene / humans:
TEST-DOUBLE providers (Menagerie Gen3 + project-authored capsule humans). Files are copied unedited from the run
directory; plantlog npz chunks were left out for size.

Verdict: verdict.txt (14/22 exercised, 8/14 held). FAIL rows and their causes: docs/mega/reports/scenarios.md.
