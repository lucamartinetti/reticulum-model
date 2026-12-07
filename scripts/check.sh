#!/usr/bin/env bash
# Run every check in specs/*.cfg (or the ones given) and compare with its
# "\* EXPECT:" line: "pass", or the name of the invariant TLC should report
# as violated. Counterexamples go to runs/<check>.trace.txt.
# CHECK_TIMEOUT (seconds) stops a check that runs longer; it is reported as
# "timeout". TLC_WORKERS sets TLC's worker threads (default: all cores).
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
mkdir -p runs
cfgs=("$@"); [ ${#cfgs[@]} -eq 0 ] && cfgs=(specs/*.cfg)
fail=0
for cfg in "${cfgs[@]}"; do
    name="$(basename "${cfg%.cfg}")"
    expect="$(sed -n 's/^\\\* EXPECT: *//p' "$cfg" | head -1)"
    out="$root/runs/$name.out"; json="$root/runs/$name.json"; rm -f "$json"
    start=$(date +%s)
    timeout "${CHECK_TIMEOUT:-0}" scripts/tlc.sh "$cfg" -dumpTrace json "$json" > "$out" 2>&1
    rc=$?
    secs=$(( $(date +%s) - start ))
    states="$(sed -n 's/^\([0-9,]*\) states generated.*/\1/p' "$out" | tail -1)"
    if grep -q "No error has been found" "$out"; then got=pass
    else got="$(sed -n 's/^Error: Invariant \(.*\) is violated\.$/\1/p' "$out" | head -1)"
         [ -z "$got" ] && [ $rc -eq 124 ] && got=timeout
         [ -z "$got" ] && got="error (see $out)"
    fi
    [ -s "$json" ] && scripts/trace.py "$json" > "$root/runs/$name.trace.txt"
    if [ "$got" = "$expect" ]; then mark=ok; else mark=UNEXPECTED; fail=1; fi
    printf '%-10s %-28s expect %-24s got %-24s %8s states %4ss\n' "$mark" "$name" "$expect" "$got" "$states" "$secs"
done
exit $fail
