"""Replay findings on running reference instances.

    .venv/bin/python -m harness.repro            # all
    .venv/bin/python -m harness.repro F2 F3      # some

Each run writes its step log to runs/repro-<ID>.txt and the instances' own
Reticulum logs to runs/repro-<ID>-logs/.
"""

import os
import sys
import time

from harness.net import ROOT
from harness import scenarios


def run(fid):
    lines = []

    def log(text):
        lines.append(text)
        print(text, flush=True)

    fn = scenarios.SCENARIOS[fid]
    doc = (fn.__doc__ or "the same steps without the trigger, which should work normally").strip()
    log(f"{fid}: {doc}")
    start = time.time()
    try:
        ok, summary = fn(log)
    except Exception as e:  # a scenario that cannot follow its trace did not reproduce
        ok, summary = False, f"harness error: {e}"
    verdict = "REPRODUCED" if ok else "NOT REPRODUCED"
    log(f"{fid}: {verdict} ({time.time() - start:.1f} s): {summary}\n")
    os.makedirs(os.path.join(ROOT, "runs"), exist_ok=True)
    with open(os.path.join(ROOT, "runs", f"repro-{fid}.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return ok


def main(argv):
    ids = argv or list(scenarios.SCENARIOS)
    results = {fid: run(fid) for fid in ids}
    print("summary: " + ", ".join(f"{k} {'reproduced' if v else 'NOT reproduced'}" for k, v in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
