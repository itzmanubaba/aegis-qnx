#!/usr/bin/env bash
# Model-check the AEGIS-QNX failover protocol with TLC (formal/AegisFailover.tla).
#
#   shipped    the code as built: every invariant and liveness property must hold
#   reuseaddr  negative control: non-exclusive bind of :5555 must produce split brain
#   prefix     regression: the pre-fix shadow (hand over to a fenced pid) must be caught
#
# Env: TLA2TOOLS_JAR (default ~/.cache/aegis/tla2tools.jar, downloaded + sha256-checked)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

TLA_VERSION=1.8.0
TLA_SHA256=df7cef5d37bcca879817424c001696e07fd094d68a72690449af3045fd972469
JAR="${TLA2TOOLS_JAR:-$HOME/.cache/aegis/tla2tools.jar}"
if [[ ! -f "$JAR" ]]; then
  mkdir -p "$(dirname "$JAR")"
  curl -fsSL -o "$JAR.tmp" \
    "https://github.com/tlaplus/tlaplus/releases/download/v$TLA_VERSION/tla2tools.jar"
  mv "$JAR.tmp" "$JAR"
fi
echo "$TLA_SHA256  $JAR" | sha256sum -c --quiet - || { echo "tla2tools.jar checksum mismatch" >&2; exit 1; }

META="$(mktemp -d)"
trap 'rm -rf "$META"; rm -f AegisFailover_TTrace_*.tla' EXIT

run() {  # run <config> <expected: pass | "<property> is violated">
  local cfg="$1" expect="$2" out
  out="$(java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -workers auto -config "AegisFailover_$cfg.cfg" \
         -metadir "$META/$cfg" AegisFailover.tla 2>&1 || true)"
  local states
  states="$(grep -oE '[0-9]+ distinct states found' <<<"$out" | tail -n 1)"
  if [[ "$expect" == pass ]]; then
    grep -q "Model checking completed. No error has been found." <<<"$out" \
      || { echo "$out" | tail -n 40; echo "FAIL  $cfg: expected all properties to hold" >&2; return 1; }
    echo "PASS  $cfg: all invariants and liveness properties hold ($states)"
  else
    grep -q "$expect" <<<"$out" \
      || { echo "$out" | tail -n 40; echo "FAIL  $cfg: expected '$expect'" >&2; return 1; }
    echo "PASS  $cfg: TLC finds the expected counterexample ($expect)"
  fi
}

run shipped pass
run reuseaddr "Invariant NoSplitBrain is violated"
run prefix "Invariant NeverHandOverToFenced is violated"
