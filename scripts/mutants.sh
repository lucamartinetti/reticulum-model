#!/usr/bin/env bash
# Mutation tests: each config in specs/mutants/ runs a check that passes on
# the reference model, with one deliberate bug switched on (Mutant). The bug
# is "killed" when an invariant fails, "survived" when the check passes.
#   scripts/mutants.sh [specs/mutants/<file>.cfg ...]
# The summary per mutant goes to runs/mutants.txt.
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
mkdir -p runs/mutants
cfgs=("$@"); [ ${#cfgs[@]} -eq 0 ] && cfgs=(specs/mutants/*.cfg)
for cfg in "${cfgs[@]}"; do
    name="$(basename "${cfg%.cfg}")"
    out="runs/mutants/$name.out"
    timeout "${CHECK_TIMEOUT:-0}" env TLC_MODULE="$root/specs/${name%%.*}.tla" scripts/tlc.sh "$cfg" > "$out" 2>&1
    rc=$?
    if grep -q "No error has been found" "$out"; then got=survived
    else
        inv="$(sed -n 's/^Error: Invariant \(.*\) is violated\.$/\1/p' "$out" | head -1)"
        if [ -n "$inv" ]; then got="killed by $inv"
        elif [ $rc -eq 124 ]; then got=timeout
        else got="error (see $out)"; fi
    fi
    printf '%-50s %s\n' "$name" "$got"
done
