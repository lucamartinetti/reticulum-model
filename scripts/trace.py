#!/usr/bin/env python3
"""Print a TLC counterexample (from -dumpTrace json FILE) one line per step.

Usage: scripts/trace.py trace.json
"""
import json, sys

def none(v): return v in (None, "None")

def ann(p):
    if p["kind"] == "pr":
        return f"PR#{p['id']} from {p['tid']}"
    tid = "" if none(p["tid"]) else f" via {p['tid']}"
    ctx = " (path response)" if p["ctx"] == "pr" else ""
    return f"announce #{p['id']} em={p['em']} hops={p['hops']}{tid}{ctx}"

def path(e):
    if none(e): return "-"
    blobs = ",".join(f"#{b['id']}@{b['em']}" for b in e["blobs"])
    flags = "".join([" EXPIRED" if e["expired"] else "", " UNRESP" if e["unresp"] else ""])
    return f"via {e['nh']} {e['hops']}h on {e['med']} [{blobs}]{flags}"

def at(e):
    if none(e): return "-"
    kind = f"PR-answer on {e['attached']}" if e["block"] else "rebroadcast"
    dd = f" dedup={sorted(e['dedup'])}" if e["dedup"] else ""
    return f"{kind} #{e['ann']['id']} hops={e['hops']} tries={e['retries']} heard={e['lclrb']}{dd}"

def link(k):
    s, m, r = [x.strip(' "') for x in k.strip("<>").split(",")]
    return s, m, r

def main():
    d = json.load(open(sys.argv[1]))
    steps = d["counterexample"]["action"]
    for i, (before, act, after) in enumerate(steps, 1):
        b, a = before[1], after[1]
        name = act["name"]
        notes = []
        for k in b["chan"]:
            cb, ca = b["chan"][k], a["chan"][k]
            s, m, r = link(k)
            if len(ca) < len(cb) and ca == cb[1:]:
                if name == "Lose": notes.append(f"LOST {ann(cb[0])} {s}->{r} on {m}")
                else: notes.append(f"{r} gets {ann(cb[0])} on {m}")
            elif len(ca) < len(cb):
                notes.append(f"LOST a packet {s}->{r} on {m}")
        sent = {}
        for k in a["chan"]:
            cb, ca = b["chan"][k], a["chan"][k]
            if len(ca) > len(cb) or (len(ca) == len(cb) and ca and ca != cb):
                s, m, r = link(k)
                sent.setdefault((s, ann(ca[-1])), []).append(f"{r}@{m}")
        for (s, p), to in sent.items():
            notes.append(f"{s} sends {p} -> {', '.join(sorted(to))}")
        for var, fmt in (("path", path), ("at", at), ("held", at)):
            for n in a[var]:
                if a[var][n] != b[var][n]:
                    notes.append(f"{var}[{n}]: {fmt(a[var][n])}")
        for var, what in (("ingq", "held by ingress control"), ("capq", "in the cap queue")):
            for n in a.get(var, {}):
                for m in a[var][n]:
                    x, y = b[var][n][m], a[var][n][m]
                    if x != y:
                        notes.append(f"{n} on {m}, {what}: " + ("-" if none(y) else ann(y)))
        for var in ("clock", "prPending", "foreignCancel"):
            if a[var] != b[var]:
                notes.append(f"{var} = {a[var]}")
        print(f"{i:2d}. {name}: " + "; ".join(notes))
    last = steps[-1][2][1]
    print("\nfinal paths: " + "; ".join(f"{n}: {path(e)}" for n, e in last["path"].items()))

if __name__ == "__main__":
    main()
