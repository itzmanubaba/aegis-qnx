#!/usr/bin/env bash
# Model-check every AEGIS-QNX TLA+ model with TLC.
#
# Every formal/<Module>_<name>.cfg declares on one line what TLC must report:
#   \* EXPECT: pass                              all invariants and properties hold
#   \* EXPECT: Invariant <Name> is violated      TLC must find this counterexample
#   \* EXPECT: Temporal properties were violated
#   \* EXPECT: Action property <Name> ...        (any literal TLC output line)
# Configs named *_NC.cfg are NEGATIVE CONTROLS (CONTRACT §9 qnx-formal): they must
# declare a violation and TLC must find it; a negative control that does not show
# its hazard fails this script (it would mean the model cannot see the hazard).
#
# Usage: formal/check.sh [--evidence] [--only <glob>]
#   --evidence   also write raw TLC logs + summary + manifest to
#                codelab/evidence/qnx-formal/<run_id>[_FAILED]/ (latest moves only on PASS)
#   --sweep      with --evidence: also run formal/sweep.sh and store its table + raw logs
#   --only GLOB  run only configs matching GLOB (e.g. 'AegisV2*')
# Env: TLA2TOOLS_JAR (default ~/.cache/aegis/tla2tools-<version>.jar, downloaded + sha256-checked)
#      TLC_WORKERS (default 16), TLC_CPUS (default 8-47 when the host has >= 48 CPUs)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
cd "$HERE"

EVIDENCE=0
AEGIS_FORMAL_STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
export AEGIS_FORMAL_STARTED
SWEEP=0
ONLY='*'
while [[ $# -gt 0 ]]; do
  case "$1" in
    --evidence) EVIDENCE=1; shift ;;
    --sweep) SWEEP=1; shift ;;
    --only) ONLY="$2"; shift 2 ;;
    -h|--help) sed -n '2,20p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "check.sh: unknown argument '$1'" >&2; exit 2 ;;
  esac
done

TLA_VERSION=1.7.4   # stable release; v1.8.0 is a rolling pre-release whose jar (and hash) changes
TLA_SHA256=936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88
JAR="${TLA2TOOLS_JAR:-$HOME/.cache/aegis/tla2tools-$TLA_VERSION.jar}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
if [[ ! -f "$JAR" ]]; then
  # download to a private temp file and verify BEFORE it enters the cache (SCRIPTS1-09)
  mkdir -p "$(dirname "$JAR")"
  curl -fsSL -o "$WORK/tla2tools.jar" \
    "https://github.com/tlaplus/tlaplus/releases/download/v$TLA_VERSION/tla2tools.jar"
  echo "$TLA_SHA256  $WORK/tla2tools.jar" | sha256sum -c --quiet - \
    || { echo "downloaded tla2tools.jar checksum mismatch; not cached" >&2; exit 1; }
  mv "$WORK/tla2tools.jar" "$JAR"
fi
echo "$TLA_SHA256  $JAR" | sha256sum -c --quiet - || { echo "tla2tools.jar checksum mismatch" >&2; exit 1; }

WORKERS="${TLC_WORKERS:-16}"
PIN=()
if [[ -z "${TLC_CPUS:-}" && "$(nproc)" -ge 48 ]]; then TLC_CPUS=8-47; fi
if [[ -n "${TLC_CPUS:-}" ]] && command -v taskset >/dev/null; then PIN=(taskset -c "$TLC_CPUS"); fi

LOGDIR="$WORK/logs"; mkdir -p "$LOGDIR"
SUMMARY="$WORK/summary.tsv"; : > "$SUMMARY"
fail=0; n=0

for cfg in $ONLY.cfg; do
  [[ -f "$cfg" ]] || continue
  name="${cfg%.cfg}"; module="${name%%_*}"
  [[ -f "$module.tla" ]] || { echo "FAIL  $name: no module $module.tla" >&2; fail=1; continue; }
  expect="$(sed -n 's/^\\\* EXPECT: //p' "$cfg" | head -n 1)"
  if [[ -z "$expect" ]]; then echo "FAIL  $name: no '\\* EXPECT:' line" >&2; fail=1; continue; fi
  if [[ "$name" == *_NC && "$expect" == pass ]]; then
    echo "FAIL  $name: a negative control must expect a violation" >&2; fail=1; continue
  fi
  n=$((n + 1))
  log="$LOGDIR/$name.log"
  t0=$(date +%s)
  # -cleanup is not used: the metadir is private and removed with $WORK
  "${PIN[@]}" java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -workers "$WORKERS" \
      -config "$cfg" -metadir "$WORK/meta/$name" "$module.tla" > "$log" 2>&1 || true
  t1=$(date +%s)
  rm -f "${module}"_TTrace_*.tla "${module}"_TTrace_*.bin
  states="$(grep -oE '[0-9]+ distinct states found' "$log" | tail -n 1 | cut -d' ' -f1)"
  states="${states:-?}"
  if grep -qE '^Error: (Parsing|TLC threw|The operator|.*cannot be used)|Semantic errors|Parse Error' "$log"; then
    tail -n 30 "$log"; echo "FAIL  $name: TLC did not run the model" >&2; fail=1; verdict=FAIL
  elif [[ "$expect" == pass ]]; then
    if grep -q "Model checking completed. No error has been found." "$log"; then
      verdict=PASS; echo "PASS  $name: all invariants and properties hold ($states distinct states, $((t1 - t0)) s)"
    else
      grep -E '^Error:' "$log" | head -n 3; echo "FAIL  $name: expected all properties to hold" >&2
      fail=1; verdict=FAIL
    fi
  else
    if grep -qF "$expect" "$log"; then
      verdict=PASS
      kind=$([[ "$name" == *_NC ]] && echo "negative control shows its hazard" || echo "expected counterexample found")
      echo "PASS  $name: $kind ($expect; $states distinct states, $((t1 - t0)) s)"
    else
      grep -E '^Error:|No error has been found' "$log" | head -n 3
      if [[ "$name" == *_NC ]]; then
        echo "FAIL  $name: NEGATIVE CONTROL DID NOT SHOW ITS HAZARD (expected '$expect')" >&2
      else
        echo "FAIL  $name: expected '$expect'" >&2
      fi
      fail=1; verdict=FAIL
    fi
  fi
  printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$expect" "$verdict" "$states" "$((t1 - t0))" >> "$SUMMARY"
done

[[ $n -gt 0 ]] || { echo "check.sh: no configs matched '$ONLY'" >&2; exit 2; }

# The refinement map's C anchors must still exist (L-32): fail on drift.
if [[ "$ONLY" == '*' ]]; then
  if python3 "$HERE/anchors.py" --repo "$REPO" > "$WORK/anchors.txt" 2>&1; then
    echo "PASS  anchors: $(tail -n 1 "$WORK/anchors.txt")"
  else
    cat "$WORK/anchors.txt"; echo "FAIL  anchors: refinement map out of date" >&2; fail=1
  fi
fi

if [[ $EVIDENCE -eq 1 ]]; then
  SWEEP_ARGS=()
  if [[ $SWEEP -eq 1 ]]; then
    OUT="$WORK/sweep" TLA2TOOLS_JAR="$JAR" TLC_WORKERS="$WORKERS" "$HERE/sweep.sh" | tee "$WORK/sweep.txt"
    SWEEP_ARGS=(--sweep "$WORK/sweep.txt" --sweep-logs "$WORK/sweep")
  fi
  python3 "$HERE/evidence.py" --repo "$REPO" --logs "$LOGDIR" --summary "$SUMMARY" \
    --anchors "$WORK/anchors.txt" --result "$([[ $fail -eq 0 ]] && echo PASS || echo FAIL)" \
    --jar "$JAR" --workers "$WORKERS" --cmdline "formal/check.sh --evidence$([[ $SWEEP -eq 1 ]] && echo ' --sweep') --only $ONLY" "${SWEEP_ARGS[@]}"
fi

if [[ $fail -ne 0 ]]; then echo "formal/check.sh: FAILED" >&2; exit 1; fi
echo "formal/check.sh: all $n configurations behaved as declared"
