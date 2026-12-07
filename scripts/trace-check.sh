#!/usr/bin/env bash
# Check one logged run of the real code against the model:
#   scripts/trace-check.sh line runs/traces/line-1.ndjson
# Prints ACCEPTED, or how many steps matched. TLC's full output, with its
# coverage report (which parts of the model the run went through), goes
# next to the log as <name>.tlc.txt.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
topo="$1"; trace="$(realpath "$2")"
# the model module for a harness topology: lora-gateway -> TraceLora
case "${topo%%-*}" in
    line) mod=TraceLine ;; lora) mod=TraceLora ;; ring) mod=TraceRing ;; diamond) mod=TraceDiamond ;;
    *) echo "unknown topology $topo" >&2; exit 2 ;;
esac
full="${trace%.ndjson}.tlc.txt"
TRACE="$trace" TLC_WORKERS=1 TLC_MODULE="$root/specs/$mod.tla" "$root/scripts/tlc.sh" "$root/specs/trace/$mod.cfg" \
    -coverage 60 > "$full" 2>&1 || true
grep -E 'ACCEPTED|matched steps|Error|error|Exception' "$full" | head -20
