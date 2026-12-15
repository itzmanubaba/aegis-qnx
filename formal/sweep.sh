#!/usr/bin/env bash
# Measure how AegisV2Failover's tight undriven bound scales with Hang / ExitTicks / faults.
# For each (faults, exclusive, Hang, ExitTicks) it runs TLC on _shipped with UndrivenBound = b
# for b = lo..hi and prints PASS/FAIL per b; the smallest PASS is the tight bound of that instance.
# Raw TLC logs go to $OUT (default: a temp dir, printed).  Used for the README's extrapolation remark.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$HERE"
JAR="${TLA2TOOLS_JAR:-$HOME/.cache/aegis/tla2tools-1.7.4.jar}"
OUT="${OUT:-$(mktemp -d)}"; mkdir -p "$OUT"
PIN=(); command -v taskset >/dev/null && [[ "$(nproc)" -ge 48 ]] && PIN=(taskset -c 8-47)
echo "faults excl Hang Exit bound result distinct_states   (logs: $OUT)"
while read -r f x h e lo hi; do
  for ((b = lo; b <= hi; b++)); do
    name="f${f}_x${x}_h${h}_e${e}_b${b}"
    sed "s/MaxFaults = 3/MaxFaults = $f/;s/ExclusiveBind = FALSE/ExclusiveBind = $x/;s/Hang = 2/Hang = $h/;s/ExitTicks = 3/ExitTicks = $e/;s/UndrivenBound = 6/UndrivenBound = $b/" \
      AegisV2Failover_shipped.cfg > "$OUT/$name.cfg"
    cp AegisV2Failover.tla "$OUT/"
    (cd "$OUT" && "${PIN[@]}" java -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -workers "${TLC_WORKERS:-16}" \
       -config "$name.cfg" -metadir "$OUT/meta_$name" AegisV2Failover.tla > "$name.log" 2>&1 || true)
    rm -rf "$OUT/meta_$name" "$OUT"/AegisV2Failover_TTrace_*
    r=$(grep -q "No error has been found" "$OUT/$name.log" && echo PASS || (grep -q "BoundedUndriven is violated" "$OUT/$name.log" && echo FAIL || echo ERROR))
    s=$(grep -oE '[0-9]+ distinct states found' "$OUT/$name.log" | tail -n 1 | cut -d' ' -f1)
    echo "$f $x $h $e $b $r ${s:-?}"
  done
done <<'GRID'
1 FALSE 2 3 3 4
1 FALSE 3 3 4 5
1 TRUE 2 3 4 5
1 TRUE 3 4 5 6
3 FALSE 2 3 5 6
3 FALSE 3 3 7 8
3 TRUE 2 3 6 7
3 TRUE 3 4 8 9
GRID
