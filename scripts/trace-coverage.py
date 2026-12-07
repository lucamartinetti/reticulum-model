#!/usr/bin/env python3
"""Which parts of the model did the real code's runs go through?

    scripts/trace-coverage.py [runs/traces/*.tlc.txt]

Each trace check (scripts/trace-check.sh) keeps TLC's coverage report: how
often each expression of the model was evaluated while matching a logged
run of the real code. This adds them up over all runs and prints, for each
definition in specs/Routing.tla, how many of its expressions were reached,
and the source of those never reached.

"Reached" means the expression was evaluated in a state equal to a state
the real code was in. An action's body is only evaluated once its guard
holds, so a reached assignment is a branch the model could take there; the
state comparison after each step keeps only the branch the code took.
"""
import collections
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOC = re.compile(r"^[|\s]*line (\d+), col (\d+) to line (\d+), col (\d+) of module Routing: (\d+)")
DEF = re.compile(r"^([A-Z][A-Za-z0-9]*)(\(.*?\))? *==")


def definitions(src):
    """[(name, first line, last line)] for top-level definitions."""
    starts = [(i + 1, m.group(1)) for i, line in enumerate(src) if (m := DEF.match(line))]
    out = []
    for k, (line, name) in enumerate(starts):
        end = starts[k + 1][0] - 1 if k + 1 < len(starts) else len(src)
        out.append((name, line, end))
    return out


def main(argv):
    files = argv or sorted(glob.glob(os.path.join(ROOT, "runs", "traces", "*.tlc.txt")))
    counts = collections.Counter()
    seen = set()
    for f in files:
        for line in open(f):
            m = LOC.match(line)
            if m:
                key = tuple(int(x) for x in m.groups()[:4])
                seen.add(key)
                counts[key] += int(m.group(5))
    src = open(os.path.join(ROOT, "specs", "Routing.tla")).read().splitlines()
    defs = definitions(src)
    per = collections.defaultdict(lambda: [0, 0, []])
    for key in seen:
        for name, a, b in defs:
            if a <= key[0] <= b:
                per[name][0] += 1
                if counts[key] > 0:
                    per[name][1] += 1
                else:
                    per[name][2].append(key)
                break
    total = sum(v[0] for v in per.values())
    hit = sum(v[1] for v in per.values())
    print(f"{len(files)} runs; {hit} of {total} expressions of Routing.tla reached ({100 * hit / max(total, 1):.0f}%)\n")
    for name, a, b in defs:
        if name not in per:
            continue
        n, h, missed = per[name]
        print(f"{name:24} {h:4} of {n:4}")
        for key in sorted(missed):
            l1, c1, l2, c2 = key
            text = src[l1 - 1][c1 - 1:] if l1 == l2 else src[l1 - 1][c1 - 1:] + " ..."
            if l1 == l2:
                text = src[l1 - 1][c1 - 1:c2]
            print(f"      never: line {l1}: {text.strip()[:100]}")


if __name__ == "__main__":
    main(sys.argv[1:])
