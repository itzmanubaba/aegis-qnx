# Reproduce: copy shared/{aegis_proto_v2.h,aegis_params_v2.h,vectors/v2_vectors.json} and qnx_target/src/v2/*.h of a
# qnx-core tree into <dir>/shared and <dir>/v2, then from host_sim/: python ../codelab/evidence/proto-py/c_sync_check.py <dir>
import sys, tempfile, pathlib, time, traceback
sys.path[:0] = ["tests", "."]
import test_protocol_sync as T
base = pathlib.Path(sys.argv[1])
def step(name, fn):
    try: r = fn(); print(f"{name}: OK {r if r is not None else ''}")
    except AssertionError as e: print(f"{name}: FAIL {str(e)[:600]}")
step("proto header", lambda: T.check_proto_header(base/"shared/aegis_proto_v2.h", pathlib.Path(tempfile.mkdtemp())))
step("vectors json", lambda: T.check_vectors_json(base/"shared/vectors/v2_vectors.json"))
r = T._gcc_compiles(base/"shared/aegis_params_v2.h"); print("params header compiles:", r.returncode == 0, r.stderr.strip().splitlines()[-1:] )
step("params header", lambda: T.check_params_header(base/"shared/aegis_params_v2.h"))
t0 = time.time()
lib = T.build_wire_shim(pathlib.Path(tempfile.mkdtemp()), [base/"v2", base/"shared"])
n, classes, drift = T.run_differential(lib)
print(f"differential: {n} frames in {time.time()-t0:.1f}s; python-only-rule classes {classes}; drift {len(drift)}")
for d in drift[:12]: print("  DRIFT", d)
from collections import Counter
print(Counter((d[0], d[1], d[2]) for d in drift))
