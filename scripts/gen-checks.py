#!/usr/bin/env python3
"""Write the topology modules and every check's .cfg from the tables below.

    scripts/gen-checks.py

specs/MC_<Topology>.tla      the networks
specs/MC_<Topology>.<check>.cfg   reference-behaviour checks (scripts/check.sh)
specs/trace/Trace<Topology>.cfg   trace validation (scripts/trace-check.sh)
specs/mutants/<mutant>.<check>.cfg   mutation tests (scripts/mutants.sh)

Edit this file, not the generated ones.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPECS = os.path.join(ROOT, "specs")

# -- networks ----------------------------------------------------------------

TOPOLOGIES = {
    "Line": dict(
        doc="d --m1-- a --m2-- b --m3-- c, point-to-point links (TCP-like).\n"
            "   a and b are transport nodes, c is a leaf.",
        nodes="dabc", transport="ab",
        media={"m1": "da", "m2": "ab", "m3": "bc"}, shared=[],
        modes={}),
    "Lora": dict(
        doc="d --p1-- a, then a, b, c share one LoRa channel L. All but d are\n"
            "   transport nodes; d is a destination behind a point-to-point link.",
        nodes="dabc", transport="abc",
        media={"p1": "da", "L": "abc"}, shared=["L"],
        modes={"gateway": [("a", "L", "gateway")],
               "ap": [("a", "L", "ap")],
               "roaming": [("c", "L", "roaming")],
               "boundary": [("a", "p1", "boundary")]}),
    "Ring": dict(
        doc="d --p1-- a, and a, b, c in a triangle of point-to-point links\n"
            "   (ab, bc, ca). a, b and c are transport nodes: two ways round.",
        nodes="dabc", transport="abc",
        media={"p1": "da", "ab": "ab", "bc": "bc", "ca": "ca"}, shared=[],
        modes={}),
    "Diamond": dict(
        doc="d reaches c two ways: d --m1-- a --m3-- c and d --m2-- b --m4-- c.\n"
            "   a and b are transport nodes, c is a leaf.",
        nodes="dabc", transport="ab",
        media={"m1": "da", "m2": "db", "m3": "ac", "m4": "bc"}, shared=[],
        modes={"gateway": [("a", "m3", "gateway"), ("b", "m4", "gateway")]}),
}

# -- checks ------------------------------------------------------------------

DEFAULTS = dict(MaxClock=4, MaxIds=2, MaxLoss=0, MaxExpire=0, MaxUnresp=0, MaxRestarts=0,
                MaxClockBack=0, MaxPR=0, MaxRateBlocks=0, MaxHolds=0, MaxHops=6,
                DistinctSeconds=True, Features=(), Capped=(), Modes=None)

ALL_FIXES = ("pass-on-after-pr", "feasible-unresp", "same-announce", "leaf-no-answer")
ALL_FEATURES = ("ratelimit", "restore", "capqueue", "ingress", "priority", "rebalance")

# Properties that should hold everywhere. NoStorm needs the transmission
# counter (TrackTx), which multiplies the state space: it is checked in the
# baselines and the mutation tests only.
SAFE = ("TypeOK", "NextHopAdjacent", "HopsAtLeastDistance")

# (topology, name, description, expect, expect with all fixes or None, settings, invariants)
CHECKS = [
    # -- findings from the first round, unchanged ------------------------------
    ("Line", "baseline", "nothing lost or expired, no path requests, distinct seconds: no loops, "
     "and every node learns the newest announce.", "pass", "pass",
     dict(MaxIds=3), SAFE + ("NoStorm", "NoLoop", "NextHopForwards", "ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Line", "foreign-cancel", "F4: an older announce cancels the retry of a newer one.",
     "NoForeignCancel", "pass", dict(MaxIds=3), ("NoForeignCancel",)),
    ("Line", "held", "F2: a path request answered while the announce waits to be passed on.",
     "ConvergedWhenQuiet", "pass", dict(MaxIds=3, MaxPR=1), ("ConvergedWhenQuiet",)),
    ("Line", "same-second", "F1: a path response and a broadcast in the same second.",
     "ConvergedWhenQuiet", "pass", dict(MaxClock=2, MaxIds=3, MaxPR=1, DistinctSeconds=False),
     ("ConvergedWhenQuiet",)),
    ("Line", "restart", "F5 (by design): a restarted node takes back its own announce from downstream.",
     "NoLoop", None, dict(MaxRestarts=1), ("NoLoop",)),
    ("Line", "unresponsive", "F3: a path marked unresponsive takes back its own announce from downstream.",
     "NoLoop", "pass", dict(MaxUnresp=1), ("NoLoop",)),
    ("Lora", "lossy", "loops on the shared channel with nothing restarted, expired or marked: "
     "one loss, one path request.", "pass", None,
     dict(MaxClock=2, MaxIds=1, MaxLoss=1, MaxPR=1), SAFE + ("NoLoop", "NextHopForwards")),
    ("Lora", "overheard", "F6: on a shared channel the responder's own next hop overhears a path response.",
     "NoLoopFromPathResponse", "NoLoopFromPathResponse",
     dict(MaxClock=3, MaxIds=1, MaxLoss=1, MaxRestarts=1, MaxPR=1), ("NoLoopFromPathResponse",)),

    # -- more networks -----------------------------------------------------------
    ("Ring", "baseline", "two ways round, nothing lost: no loops, every node learns the newest announce.",
     "pass", "pass", dict(MaxIds=2),
     SAFE + ("NoLoop", "NextHopForwards", "ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Ring", "requests", "F9: a second path request overwrites the held announce.",
     "ConvergedWhenQuiet", "ConvergedWhenQuiet",
     dict(MaxIds=1, MaxPR=2), SAFE + ("NoLoop", "NextHopForwards", "ConvergedWhenQuiet")),
    ("Ring", "lossy", "two ways round, one loss and one path request.", "pass", "pass",
     dict(MaxIds=1, MaxLoss=1, MaxPR=1), SAFE + ("NoLoop", "NextHopForwards")),
    ("Diamond", "baseline", "two equal ways to the leaf: no loops, every node learns the newest announce.",
     "pass", "pass", dict(MaxIds=2),
     SAFE + ("NoLoop", "NextHopForwards", "ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Diamond", "batched", "F7: path requests batched at a leaf: the leaf answers them itself.",
     "NextHopForwards", "pass", dict(MaxIds=1, MaxClock=1, MaxPR=2),
     SAFE + ("NextHopForwards",)),

    # -- after faults: does the next announce repair everything? ---------------
    ("Line", "repair", "one fault of each kind, then the next announce (F2, the request being a failed link's rediscovery).",
     "RepairedByNextAnnounce", None,
     dict(MaxIds=2, MaxLoss=1, MaxExpire=1, MaxUnresp=1, MaxRestarts=1), ("RepairedByNextAnnounce",)),
    ("Ring", "repair-loss", "a loss, then the next announce.", "pass", "pass",
     dict(MaxIds=2, MaxClock=3, MaxLoss=1), ("RepairedByNextAnnounce",)),
    ("Ring", "repair-expire", "an expiry, then the next announce.", "pass", "pass",
     dict(MaxIds=2, MaxClock=3, MaxExpire=1), ("RepairedByNextAnnounce",)),
    ("Ring", "repair-unresp", "a failed link, then the next announce.", "pass", "pass",
     dict(MaxIds=2, MaxClock=3, MaxUnresp=1), ("RepairedByNextAnnounce",)),
    ("Ring", "repair-restart", "a crash, then the next announce.", "pass", "pass",
     dict(MaxIds=2, MaxClock=3, MaxRestarts=1), ("RepairedByNextAnnounce",)),

    # -- interface modes ---------------------------------------------------------
    ("Lora", "gateway", "a's LoRa interface in gateway mode: it searches for paths it lacks.",
     "pass", "pass", dict(MaxIds=1, MaxPR=1, Modes="gateway"),
     SAFE + ("NoLoop", "NextHopForwards", "NoLoopFromPathResponse")),
    ("Lora", "ap", "a's LoRa interface in access-point mode: no broadcast announces on it.",
     "pass", "pass", dict(MaxIds=1, MaxClock=2, MaxPR=2, Modes="ap"),
     SAFE + ("NoLoop", "NextHopForwards", "NoLoopFromPathResponse")),
    ("Lora", "roaming", "c's LoRa interface in roaming mode.", "pass", "pass",
     dict(MaxIds=1, MaxPR=1, Modes="roaming"), SAFE + ("NoLoop", "NextHopForwards")),
    ("Lora", "boundary", "a's link to d in boundary mode (F3 when the failed link came in on L).", "NoLoop", "pass",
     dict(MaxIds=1, MaxPR=1, MaxUnresp=1, Modes="boundary"), SAFE + ("NoLoop", "NextHopForwards")),
    ("Diamond", "gateway", "F7: both ways to the leaf in gateway mode.", "NextHopForwards", "pass",
     dict(MaxIds=1, MaxClock=1, MaxPR=2, Modes="gateway"), SAFE + ("NoLoop", "NextHopForwards")),

    # -- optional mechanisms -----------------------------------------------------
    ("Line", "ratelimit", "the announce rate limit blocks the destination for a while.",
     "pass", "pass", dict(MaxIds=3, MaxRateBlocks=1, Features=("ratelimit",)),
     SAFE + ("NoLoop", "NextHopForwards", "ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Ring", "restore", "crashed transport nodes reload their saved path table (F5 when nothing was saved).",
     "NoLoop", None, dict(MaxIds=2, MaxClock=3, MaxRestarts=1, MaxLoss=1, Features=("restore",)),
     ("NoLoop",)),
    ("Lora", "capqueue", "the announce cap queues rebroadcasts on the LoRa channel.",
     "pass", "pass", dict(MaxIds=2, MaxClock=3, Capped=("L",), Features=("capqueue",)),
     SAFE + ("NoLoop", "NextHopForwards", "ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Lora", "capqueue-gateway", "the announce cap on a gateway interface that searches.",
     "pass", "pass", dict(MaxIds=1, MaxPR=1, Capped=("L",), Modes="gateway",
                          Features=("capqueue",)),
     SAFE + ("NoLoop", "NextHopForwards")),
    ("Line", "ingress", "F8: a held announce is dropped once a path response arrives.",
     "ConvergedWhenQuiet", None, dict(MaxIds=2, MaxHolds=2, MaxPR=1, Features=("ingress",)),
     SAFE + ("NoLoop", "NextHopForwards", "ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Lora", "priority", "announces overtake path requests in the inbound queue.",
     "pass", None, dict(MaxClock=2, MaxIds=1, MaxLoss=1, MaxPR=1, Features=("priority",)),
     SAFE + ("NoLoop", "NextHopForwards")),
    ("Ring", "rebalance", "link proofs rewrite hop counts.", "pass", "pass",
     dict(MaxIds=1, MaxLoss=1, Features=("rebalance",)),
     SAFE + ("NoLoop", "NextHopForwards")),
]

# Mutants, and small checks that pass on the reference model and should
# fail with each mutant: (topology, name, with all fixes?, settings, invariants).
# Ring is left out: with two ways round, a mutant that survives takes longer
# than the time limit, and the same mutants are tested on the other networks.
MUTANTS = ["no-hop-increment", "accept-older", "no-requestor-check", "rebroadcast-pr",
           "drop-held", "seen-is-new", "wrong-next-hop", "more-retries", "no-tag-dedup"]
MUT_ALL = ("TypeOK", "NextHopAdjacent", "HopsAtLeastDistance", "NoStorm", "NoLoop", "NextHopForwards")
# Without NoStorm (no transmission counter): for the larger networks.
MUT_NO_TX = tuple(i for i in MUT_ALL if i != "NoStorm")
MUTATION_SUITE = [
    ("Line", "m-baseline", False, dict(MaxIds=2),
     MUT_ALL + ("ConvergedWhenQuiet", "RepairedByNextAnnounce")),
    ("Line", "m-held", True, dict(MaxIds=2, MaxPR=1), MUT_ALL + ("ConvergedWhenQuiet",)),
    ("Lora", "m-gateway", False, dict(MaxIds=1, MaxClock=1, MaxPR=1, Modes="gateway"),
     MUT_NO_TX + ("NoLoopFromPathResponse",)),
    ("Diamond", "m-baseline", False, dict(MaxIds=2), MUT_ALL + ("ConvergedWhenQuiet",)),
    # aimed at mutants the suites above never reach:
    # seen-is-new: an unresponsive path re-taking an announce it already has (F3 fix on)
    ("Line", "m-unresp", True, dict(MaxIds=2, MaxUnresp=1), MUT_ALL),
    # no-requestor-check: a restarted node asks, its downstream neighbour answers
    # although its next hop is the asker (F5's broadcast loop is not a path-response loop)
    ("Line", "m-restart-pr", False, dict(MaxIds=1, MaxRestarts=1, MaxPR=1),
     tuple(i for i in MUT_ALL if i != "NoLoop") + ("NoLoopFromPathResponse",)),
    # no-tag-dedup: one request reaches the destination over both gateways
    ("Diamond", "m-gateway-pr", False, dict(MaxIds=1, MaxPR=1, Modes="gateway"), MUT_ALL),
]

# -- writing -----------------------------------------------------------------

def tla_val(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return f'"{v}"'
    if isinstance(v, (tuple, list, set)):
        return "{" + ", ".join(tla_val(x) for x in sorted(v)) + "}"
    raise TypeError(v)


def module(name, t):
    attach = " @@ ".join(f'("{m}" :> {tla_val(set(ns))})' for m, ns in t["media"].items())
    lines = [f"{'-' * 28} MODULE MC_{name} {'-' * 28}",
             f"(* {t['doc']}\n   Generated by scripts/gen-checks.py. *)",
             "EXTENDS Routing", "",
             f"MCNodes     == {tla_val(set(t['nodes']))}",
             f"MCTransport == {tla_val(set(t['transport']))}",
             f"MCMedia     == {tla_val(set(t['media']))}",
             f"MCAttach    == {attach}",
             f"MCShared    == {tla_val(set(t['shared']))}",
             "MCNoModes   == {}"]
    for mname, triples in t["modes"].items():
        body = ", ".join(f'<<"{n}", "{m}", "{mode}">>' for n, m, mode in triples)
        lines.append(f"MCModes_{mname.replace('-', '_')} == {{{body}}}")
    lines.append("=" * 77)
    return "\n".join(lines) + "\n"


def cfg(doc, expect, s, fixes, mutant, invariants, extra=""):
    modes = "MCNoModes" if s["Modes"] is None else f"MCModes_{s['Modes'].replace('-', '_')}"
    consts = ["None = None", "Nodes <- MCNodes", 'Dest = "d"', "TransportNodes <- MCTransport",
              "Media <- MCMedia", "Attach <- MCAttach", "Shared <- MCShared", f"Modes <- {modes}",
              f"Capped = {tla_val(s['Capped'])}"]
    for k in ("MaxClock", "MaxIds", "MaxLoss", "MaxExpire", "MaxUnresp", "MaxRestarts", "MaxClockBack",
              "MaxPR", "MaxRateBlocks", "MaxHolds", "MaxHops", "DistinctSeconds"):
        consts.append(f"{k} = {tla_val(s[k])}")
    consts += [f"Features = {tla_val(s['Features'])}", f"Fixes = {tla_val(fixes)}", f"Mutant = {tla_val(mutant)}",
               f"TrackTx = {tla_val('NoStorm' in invariants)}"]
    out = [f"\\* {doc}", f"\\* EXPECT: {expect}", "\\* Generated by scripts/gen-checks.py.", "CONSTANTS"]
    out += ["    " + c for c in consts]
    out.append(extra or "SPECIFICATION Spec\nCONSTRAINT HopBound\nINVARIANTS " + " ".join(invariants))
    return "\n".join(out) + "\n"


# Checks whose counterexamples are printed in FINDINGS.md: their settings
# stay as they were when the traces were taken.
FINDING_CHECKS = {("Line", "foreign-cancel"), ("Line", "held"), ("Line", "same-second"),
                  ("Line", "restart"), ("Line", "unresponsive"), ("Lora", "overheard"),
                  ("Diamond", "batched"), ("Line", "ingress")}


def one_second(s):
    """With distinct seconds and no clock going back, the destination's clock
    only orders emissions (each one moves it on); a Tick in between changes
    the numbers, not their order, and the model only compares them. So a
    clock bound of 1 loses no behaviour and keeps the state space small."""
    if s["DistinctSeconds"] and s["MaxClockBack"] == 0:
        return dict(s, MaxClock=1)
    return s


def write(path, text, written):
    with open(path, "w") as f:
        f.write(text)
    written.append(os.path.relpath(path, ROOT))


def main():
    written = []
    for name, t in TOPOLOGIES.items():
        write(os.path.join(SPECS, f"MC_{name}.tla"), module(name, t), written)
    # drop stale generated configs
    for d in (SPECS, os.path.join(SPECS, "mutants")):
        os.makedirs(d, exist_ok=True)
        for f in os.listdir(d):
            if f.startswith("MC_") and f.endswith(".cfg") or d.endswith("mutants") and f.endswith(".cfg"):
                os.remove(os.path.join(d, f))
    by_name = {}
    for topo, name, doc, expect, expect_fixed, settings, invs in CHECKS:
        s = dict(DEFAULTS, **settings)
        by_name[(topo, name)] = (doc, s, invs)
        title = f"{topo}, {doc}"
        ref = s if (topo, name) in FINDING_CHECKS else one_second(s)
        write(os.path.join(SPECS, f"MC_{topo}.{name}.cfg"), cfg(title, expect, ref, (), "none", invs), written)
        if expect_fixed is not None:
            write(os.path.join(SPECS, f"MC_{topo}.{name}.fixed.cfg"),
                  cfg(title + " With all proposed fixes.", expect_fixed, one_second(s), ALL_FIXES, "none", invs),
                  written)
    for topo, name, fixed, settings, invs in MUTATION_SUITE:
        st = one_second(dict(DEFAULTS, **settings))
        for mutant in ["none"] + MUTANTS:
            fname = f"MC_{topo}.{name}.{mutant}.cfg"
            doc = (f"Reference for the mutation tests on {topo}.{name}: must pass." if mutant == "none"
                   else f"Mutant {mutant} on {topo}.{name}: some invariant should fail.")
            write(os.path.join(SPECS, "mutants", fname),
                  cfg(doc, "pass" if mutant == "none" else "violated", st,
                      ALL_FIXES if fixed else (), mutant, invs), written)
    # trace validation: budgets high, the log decides
    for topo in ("Line", "Lora", "Ring", "Diamond"):
        s = dict(DEFAULTS, MaxClock=100, MaxIds=100, MaxLoss=100, MaxExpire=100, MaxUnresp=100,
                 MaxRestarts=100, MaxPR=100, MaxRateBlocks=100, MaxHolds=100, MaxHops=100,
                 DistinctSeconds=False, Features=("ratelimit", "restore", "capqueue"), Capped=())
        extra = "INIT TraceInit\nNEXT TraceNext\nPOSTCONDITION Report"
        consts_cfg = cfg("Trace validation: the log is named by the TRACE environment variable.",
                         "ACCEPTED", s, (), "none", (), extra)
        # modes, capped media and features come from the log (Trace.tla)
        consts_cfg = consts_cfg.replace("Modes <- MCNoModes", "Modes <- TraceModes")
        consts_cfg = consts_cfg.replace("Capped = {}", "Capped <- TraceCapped")
        consts_cfg = consts_cfg.replace('Features = {"capqueue", "ratelimit", "restore"}', "Features <- TraceFeatures")
        write(os.path.join(SPECS, "trace", f"Trace{topo}.cfg"), consts_cfg, written)
        write(os.path.join(SPECS, f"Trace{topo}.tla"),
              f"{'-' * 28} MODULE Trace{topo} {'-' * 28}\n"
              f"(* Trace validation on the {topo} network (MC_{topo}).\n"
              f"   Generated by scripts/gen-checks.py. *)\n"
              f"EXTENDS Trace, MC_{topo}\n{'=' * 77}\n", written)
    print(f"wrote {len(written)} files", file=sys.stderr)


if __name__ == "__main__":
    main()
