#!/usr/bin/env bash
# AEGIS fuzz campaign (fuzz stream). Contract §6.1 target `make fuzz` -> this script.
#
#   FUZZ_SECONDS  wall seconds per harness (default 60)
#   FUZZ_WORKERS  libFuzzer fork workers, <= 32 (default 8)
#   FUZZ_CPUS     CPU list for taskset (default 8-47: CPUs 0-7 stay free for QEMU/plantd/dashboard)
#   FUZZ_HARNESS  space-separated subset (default: all)
# Takes the shared evidence lock (contract §0.2), so it pauses while verify-qnx / demo-video run.
set -euo pipefail
cd "$(dirname "$0")"
FUZZ_SECONDS="${FUZZ_SECONDS:-60}"
FUZZ_WORKERS="${FUZZ_WORKERS:-8}"
FUZZ_CPUS="${FUZZ_CPUS:-8-47}"
LOCK="${AEGIS_EVIDENCE_LOCK:-/tmp/aegis-evidence.lock}"
if (( FUZZ_WORKERS > 32 )); then echo "FUZZ_WORKERS must be <= 32" >&2; exit 2; fi
command -v clang >/dev/null || { echo "ERROR: clang (with libclang-rt-18-dev for libFuzzer) not found" >&2; exit 2; }
make -s all replay
make -s golden
python3 tools/make_seeds.py seeds
args=(--seconds "$FUZZ_SECONDS" --workers "$FUZZ_WORKERS" --cpus "$FUZZ_CPUS")
for h in ${FUZZ_HARNESS:-}; do args+=(--harness "$h"); done
exec flock -s "$LOCK" python3 tools/fuzz_campaign.py "${args[@]}"
