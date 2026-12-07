#!/usr/bin/env python3
"""Which lines of the reference code did the conformance runs execute?

    HARNESS_COVERAGE=$PWD/runs/coverage/.coverage .venv/bin/python -m harness.conformance ...
    scripts/code-coverage.py [--missing]

Run the conformance runs with HARNESS_COVERAGE set (each instance records
the lines it runs, harness/node.py), then this combines the records and
prints, for each part of the reference code the model describes, how many
of its lines ran. --missing also lists the lines that never ran.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RNS = os.path.join(ROOT, "ref", "Reticulum", "RNS")
COV = os.path.join(ROOT, "runs", "coverage")

# (file, first line, last line, what) at commit f55c0c6
SECTIONS = [
    ("Transport.py", 556, 620, "restore the saved path table at start"),
    ("Transport.py", 965, 1030, "announce table job: rebroadcast, retries, held announces"),
    ("Transport.py", 1094, 1176, "failed links: unresponsive mark, rediscovery request"),
    ("Transport.py", 1196, 1270, "culling: paths, path requests, in-flight and waiting requests"),
    ("Transport.py", 1761, 1880, "outbound announces: interface modes, announce cap and queue"),
    ("Transport.py", 2117, 2170, "inbound announce: prefilter, ingress control"),
    ("Transport.py", 2170, 2260, "inbound path request: tags, in-flight batching"),
    ("Transport.py", 2560, 2938, "announce processing: heard rebroadcasts, path table, rate limit, answers"),
    ("Transport.py", 3822, 3860, "expire_path, path states"),
    ("Transport.py", 3905, 3962, "request_path"),
    ("Transport.py", 3986, 4185, "path_request: local answer, table answer, recursive search"),
    ("Transport.py", 4274, 4296, "sending rediscovery requests"),
    ("Transport.py", 4463, 4480, "announce_prefilter"),
    ("Transport.py", 4527, 4600, "save_path_table"),
    ("Interfaces/Interface.py", 456, 495, "process_announce_queue"),
    ("Storage.py", 69, 110, "AnnounceRateTable.check_and_update"),
]


def main(argv):
    missing = "--missing" in argv
    if any(f.startswith(".coverage.") for f in os.listdir(COV)):
        subprocess.run([os.path.join(ROOT, ".venv", "bin", "coverage"), "combine", "-q", "--keep", "."],
                       cwd=COV, check=True)
    subprocess.run([os.path.join(ROOT, ".venv", "bin", "coverage"), "json", "-q", "-o", "coverage.json"],
                   cwd=COV, check=True)
    data = json.load(open(os.path.join(COV, "coverage.json")))["files"]
    tot_run = tot_all = 0
    for fname, a, b, what in SECTIONS:
        path = os.path.join(RNS, fname)
        f = data.get(path) or {}
        ran = {l for l in f.get("executed_lines", []) if a <= l <= b}
        miss = {l for l in f.get("missing_lines", []) if a <= l <= b}
        n = len(ran) + len(miss)
        tot_run += len(ran)
        tot_all += n
        print(f"{len(ran):4} of {n:4} lines  {fname}:{a}-{b}  {what}")
        if missing and miss:
            src = open(path).read().splitlines()
            for l in sorted(miss):
                print(f"           never ran {l}: {src[l - 1].strip()[:110]}")
    print(f"\n{tot_run} of {tot_all} lines ({100 * tot_run / max(tot_all, 1):.0f}%) of the modelled code ran")


if __name__ == "__main__":
    main(sys.argv[1:])
