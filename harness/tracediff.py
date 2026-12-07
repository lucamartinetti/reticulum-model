"""Show a logged run around one step: the step, and what changed in the state.

    .venv/bin/python -m harness.tracediff runs/traces/line-1.ndjson 8

Steps are numbered as in specs/Trace.tla (the start state is step 1).
"""

import json
import sys


def flat(state):
    out = {"clock": state["clock"], "nextId": state["nextId"]}
    for n, o in sorted(state["nodes"].items()):
        for k, v in o.items():
            out[f"{n}.{k}"] = v
    for c in state["chan"]:
        if c["pkts"]:
            out[f"chan {c['s']}->{c['r']} on {c['m']}"] = c["pkts"]
    return out


def show(v):
    if isinstance(v, dict) and v.get("has") is False:
        return "-"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}={show(x)}" for k, x in v.items() if k != "has") + "}"
    if isinstance(v, list):
        return "[" + ", ".join(show(x) for x in v) + "]"
    return str(v)


def main(argv):
    lines = [json.loads(l) for l in open(argv[0])]
    k = int(argv[1])
    for j in range(max(1, k - 3), k + 1):
        print(f"step {j}: {lines[j - 1]['action']}")
    before, after = flat(lines[k - 2]["state"]), flat(lines[k - 1]["state"])
    print(f"\nchanged by step {k}:")
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            print(f"  {key}: {show(before.get(key, '-'))}  ->  {show(after.get(key, '-'))}")
    print(f"\nstate after step {k}:")
    for key, v in after.items():
        print(f"  {key}: {show(v)}")


if __name__ == "__main__":
    main(sys.argv[1:])
