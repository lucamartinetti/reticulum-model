"""Fuzz the real code and check every run against the model.

    .venv/bin/python -m harness.conformance --topologies line lora --seeds 1-20 --steps 40 --jobs 4
    .venv/bin/python -m harness.conformance ... --recheck     # the model changed: check the logs again

Each run is logged to runs/traces/<topology>-<seed>.ndjson (harness/fuzz.py)
and checked by TLC against specs/Trace.tla (scripts/trace-check.sh). A run
the model cannot follow gets runs/traces/<name>.diff.txt with the step it
could not match.
"""

import argparse
import concurrent.futures as cf
import os
import re
import subprocess
import sys

from harness.net import ROOT

TRACES = os.path.join(ROOT, "runs", "traces")
PY = os.path.join(ROOT, ".venv", "bin", "python")


def one(topology, seed, steps, recheck=False):
    name = f"{topology}-{seed}"
    trace = os.path.join(TRACES, name + ".ndjson")
    if not (recheck and os.path.exists(trace)):
        with open(os.path.join(TRACES, name + ".log"), "w") as logf:
            r = subprocess.run([PY, "-m", "harness.fuzz", topology, str(seed), trace, str(steps)],
                               cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT, timeout=1800)
        if r.returncode != 0:
            return name, "FUZZ ERROR", f"see {name}.log"
    out = subprocess.run([os.path.join(ROOT, "scripts", "trace-check.sh"), topology, trace],
                         cwd=ROOT, capture_output=True, text=True, timeout=1800).stdout
    total = sum(1 for _ in open(trace))
    if "ACCEPTED" in out:
        return name, "accepted", f"{total} steps"
    m = re.search(r'"matched steps", (\d+), "of", (\d+)', out)
    if not m:
        return name, "CHECK ERROR", out.strip()[-300:]
    k = int(m.group(1)) + 1
    diff = subprocess.run([PY, "-m", "harness.tracediff", trace, str(k)], cwd=ROOT,
                          capture_output=True, text=True).stdout
    with open(os.path.join(TRACES, name + ".diff.txt"), "w") as f:
        f.write(diff)
    first = diff.splitlines()[min(3, len(diff.splitlines()) - 1)] if diff else ""
    return name, "REJECTED", f"at step {k} of {total}: {first}"


def seeds(spec):
    a, _, b = spec.partition("-")
    return range(int(a), int(b or a) + 1)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--topologies", nargs="+", default=["line", "lora"])
    ap.add_argument("--seeds", default="1-10")
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--recheck", action="store_true", help="check existing logs again, fuzz only missing ones")
    a = ap.parse_args(argv)
    os.makedirs(TRACES, exist_ok=True)
    runs = [(t, s) for t in a.topologies for s in seeds(a.seeds)]
    results = []
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        for name, verdict, detail in ex.map(lambda ts: one(*ts, a.steps, a.recheck), runs):
            print(f"{verdict:12} {name:10} {detail}", flush=True)
            results.append(verdict)
    ok = results.count("accepted")
    print(f"\n{ok} of {len(results)} runs accepted")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
