## fuzz stream

No third-party code or assets are vendored. Tools used at build/test time (not redistributed):

| Tool | Licence | Use |
|---|---|---|
| clang / LLVM 18 + compiler-rt (libFuzzer, ASan, UBSan), Ubuntu packages `clang`, `libclang-rt-18-dev` | Apache-2.0 WITH LLVM-exception | build and run `qnx_target/fuzz/` harnesses |
| Hypothesis 6.x (PyPI `hypothesis`) | MPL-2.0 | property tests in `host_sim/tests/test_fuzz_dashboard.py` (installed into the venv, not vendored) |

`qnx_target/fuzz/v2/ref/aegis_v2_ref.h` contains a SHA-256 / HMAC-SHA256 written from FIPS 180-4 and RFC 2104
for this project; it is checked against the FIPS 180-4 and RFC 4231 published test vectors.
