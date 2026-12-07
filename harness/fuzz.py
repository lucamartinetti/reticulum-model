"""Random runs of the real code, logged in the model's terms for trace checking.

    .venv/bin/python -m harness.fuzz line 7 runs/traces/line-7.ndjson [steps]

The coordinator picks one step at a time at random: deliver the next packet
on some channel, lose one, run a node's jobs after moving its clock on, let
the destination announce or its clock move, ask for a path, crash a node,
fail a link through a node, expire a path, save a path table, let out an
announce queued by the announce cap. After each step it reads every
instance's tables and every channel and writes one JSON line: the step and
the state, both in the terms of specs/Routing.tla (names for instances and
media, numbers for announces and path request tags in the order they were
made, the destination's clock in seconds from the start).

specs/Trace.tla then asks TLC whether the model can take the same steps
through the same states (scripts/conformance.sh runs both).
"""

import json
import random
import sys

from harness.net import Net, Packet, ScenarioError
from harness.scenarios import LINE, LINE_TRANSPORT, LORA, LORA_TRANSPORT

RING = {"p1": {"d", "a"}, "ab": {"a", "b"}, "bc": {"b", "c"}, "ca": {"c", "a"}}
DIAMOND = {"m1": {"d", "a"}, "m2": {"d", "b"}, "m3": {"a", "c"}, "m4": {"b", "c"}}

# name: (model module, media, transport nodes, shared media, {(node, medium): mode}, capped media)
TOPOLOGIES = {
    "line": ("Line", LINE, LINE_TRANSPORT, set(), {}, set()),
    "lora": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {}, set()),
    "ring": ("Ring", RING, {"a", "b", "c"}, set(), {}, set()),
    "diamond": ("Diamond", DIAMOND, {"a", "b"}, set(), {}, set()),
    "lora-gateway": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {("a", "L"): "gateway"}, set()),
    "lora-ap": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {("a", "L"): "ap"}, set()),
    "lora-roaming": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {("c", "L"): "roaming"}, set()),
    "lora-boundary": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {("a", "p1"): "boundary"}, set()),
    "lora-capped": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {("a", "L"): "gateway"}, {"L"}),
    "diamond-gateway": ("Diamond", DIAMOND, {"a", "b"}, set(), {("a", "m3"): "gateway", ("b", "m4"): "gateway"}, set()),
    # mode combinations: a boundary interface that searches only on boundary
    # and gateway interfaces; announces passed between roaming and boundary
    "line-boundary": ("Line", LINE, LINE_TRANSPORT, set(), {("b", "m2"): "boundary", ("b", "m3"): "gateway"}, set()),
    "lora-mixed": ("Lora", LORA, LORA_TRANSPORT, {"L"}, {("a", "p1"): "boundary", ("a", "L"): "roaming",
                                                          ("b", "L"): "boundary"}, set()),
    "ring-modes": ("Ring", RING, {"a", "b", "c"}, set(), {("b", "ab"): "roaming", ("b", "bc"): "boundary",
                                                         ("c", "ca"): "ap", ("a", "ab"): "gateway"}, {"bc"}),
}

# What the runs switch on, and what the model is told (specs/Trace.tla reads
# it from the first line): the announce rate limit at transport nodes, with
# a grace of 0 (odd seeds) or 1 (even seeds) instead of 5, so that it blocks
# within a run; saved path tables that a crashed transport node loads again;
# the announce cap on capped media.
RATE_TARGET, RATE_PENALTY = 3600, 0
FEATURES = ["capqueue", "ratelimit", "restore"]

START = 1_800_000_000          # every clock starts here (frozen: it moves only on ticks)
DEFAULT_BUDGET = {"ids": 4, "clock": 4, "loss": 2, "expire": 1, "linkfail": 2, "restarts": 1, "pr": 2, "save": 2,
                  "wait": 1}
WAIT = 3700.0                  # a long wait: rate blocks lift, never-used paths and requests time out


class Fuzz:
    def __init__(self, topology, seed, out, budget=None, log=lambda s: None):
        self.module, media, transport, shared, modes, capped = TOPOLOGIES[topology]
        self.modes, self.capped = modes, capped
        self.rng = random.Random(seed)
        self.budget = dict(DEFAULT_BUDGET, **(budget or {}))
        self.used = {k: 0 for k in self.budget}
        self.net = Net(media, transport, "d", shared=shared, log=log, frozen=START + 0.05,
                       modes=modes, capped=capped, rate=(RATE_TARGET, 1 if seed % 2 == 0 else 0, RATE_PENALTY))
        self.out = open(out, "w")
        self.blob_ids = {}          # blob hex -> model announce id
        self.tag_ids = {}           # tag hex -> model path request id
        self.clock = 1              # the destination's clock, model seconds
        self.links = sorted((s, m, r) for m, ns in self.net.media.items() for s in ns for r in ns if s != r)
        self.seen_by_dest = set()   # tags the destination has handled

    # -- naming --------------------------------------------------------------

    def blob_id(self, h):
        if h not in self.blob_ids:
            raise ScenarioError(f"announce {h} was not sent by the destination")
        return self.blob_ids[h]

    def note_sent(self, n, since):
        """Number announces and path request tags in the order they are made."""
        for _, p in self.net.tx[n][since:]:
            if p.is_announce and n == "d" and p.blob.hex() not in self.blob_ids:
                self.blob_ids[p.blob.hex()] = len(self.blob_ids) + 1
            if p.is_path_request and p.tag.hex() not in self.tag_ids:
                self.tag_ids[p.tag.hex()] = len(self.tag_ids) + 1

    def pkt(self, raw):
        p = Packet(raw)
        if p.is_announce:
            return {"kind": "ann", "id": self.blob_id(p.blob.hex()), "em": p.emitted - START + 1,
                    "hops": p.hops, "tid": self.net.name(p.tid) if p.tid else "",
                    "ctx": "pr" if p.is_path_response else "none"}
        if p.is_path_request:
            return {"kind": "pr", "id": self.tag_ids[p.tag.hex()], "tid": self.net.name(p.data[16:32])}
        return {"kind": "other", "type": p.ptype}

    def entry(self, e):
        if e is None:
            return {"has": False}
        return {"has": True, "id": self.blob_id(e["blob"]), "ctx": e["ctx"], "hops": e["hops"],
                "retries": e["retries"], "lclrb": e["lclrb"], "block": e["block"],
                "attached": e["attached"], "dedup": e["dedup"]}

    def snapshot(self):
        nodes = {}
        for n in self.net.nodes:
            o = self.net.call(n, "observe", self.net.dest)
            p = o["path"]
            path = {"has": False} if p is None else {
                "has": True, "nh": self.net.name(p["nh"]), "hops": p["hops"],
                "blobs": [self.blob_id(b) for b in p["blobs"]],
                "pid": self.blob_id(p["pblob"]) if p["pblob"] else 0, "pctx": p["pctx"],
                "med": p["med"], "unresp": p["unresp"], "expired": p["expired"]}
            nodes[n] = {"path": path, "at": self.entry(o["at"]), "held": self.entry(o["held"]),
                        "prp": o["prp"], "tags": sorted(self.tag_ids[t] for t in o["tags"] if t in self.tag_ids),
                        "inflight": o["inflight"], "disc": o["disc"], "engaged": o["engaged"],
                        "rblk": o["rblk"], "capq": {m: self.pkt(bytes.fromhex(raw)) for m, raw in o["capq"].items()}}
        self.obs = nodes
        with self.net.lock:
            chan = [{"s": s, "m": m, "r": r, "pkts": [self.pkt(raw) for raw in self.net.chan[(s, m, r)]]}
                    for (s, m, r) in self.links]
        return {"clock": self.clock, "nextId": len(self.blob_ids) + 1, "nodes": nodes, "chan": chan}

    def write(self, action):
        self.out.write(json.dumps({"action": action, "state": self.snapshot()}) + "\n")
        self.out.flush()

    # -- steps ---------------------------------------------------------------

    def can(self, key):
        return self.used[key] < self.budget[key]

    def spend(self, key):
        self.used[key] += 1

    def options(self):
        net, opts = self.net, []
        busy = [l for l in self.links if net.chan[l]]
        for l in busy:
            opts.append((10, ("deliver", l)))
            if self.can("loss"):
                opts.append((1, ("lose", l)))
        for n in net.nodes:
            if n != "d":            # the destination's clock moves only by "clock" steps
                opts.append((1.5, ("tick", n)))
                if self.can("wait"):
                    opts.append((0.1, ("wait", n)))
        if self.can("ids"):
            opts.append((2, ("announce",)))
        if self.can("clock"):
            opts.append((1, ("clock",)))
        for n in net.nodes:
            if n == "d":
                continue
            o = self.obs[n]
            if self.can("pr"):
                opts.append((1, ("request", n)))
            if self.can("restarts"):
                opts.append((0.5, ("crash", n)))
            if self.can("linkfail") and n in net.transport:
                for m in sorted(x for x, ns in net.media.items() if n in ns):
                    opts.append((0.3, ("linkfail", n, m)))
            if self.can("save") and n in net.transport:
                opts.append((0.4, ("save", n)))
            if o["path"]["has"] and self.can("expire") and not o["path"]["expired"]:
                opts.append((0.5, ("expire", n)))
            for m in sorted(o["capq"]):
                opts.append((4, ("release", n, m)))
        return opts

    def step(self):
        opts = self.options()
        total = sum(w for w, _ in opts)
        x = self.rng.uniform(0, total)
        for w, op in opts:
            x -= w
            if x <= 0:
                break
        net = self.net
        kind = op[0]
        if kind == "deliver":
            s, m, r = op[1]
            head = Packet(net.chan[(s, m, r)][0])
            since = len(net.tx[r])
            net.deliver(s, m, r)
            if r == "d" and head.is_path_request and head.tag.hex() not in self.seen_by_dest:
                self.seen_by_dest.add(head.tag.hex())
                net.wait_tx("d", lambda p: p.is_path_response, "a path response", since)
            self.note_sent(r, since)
            action = {"kind": "deliver", "s": s, "m": m, "r": r}
        elif kind == "lose":
            s, m, r = op[1]
            i = self.rng.randrange(len(net.chan[(s, m, r)]))
            net.lose(s, m, r, i)
            self.spend("loss")
            action = {"kind": "lose", "s": s, "m": m, "r": r, "i": i + 1}
        elif kind == "tick":
            n = op[1]
            dt = self.rng.choice([1.5, 1.5, 6.0])
            since = len(net.tx[n])
            net.tick(n, dt)
            self.note_sent(n, since)
            action = {"kind": "tick", "n": n, "dt": dt}
        elif kind == "wait":
            n = op[1]
            since = len(net.tx[n])
            net.tick(n, WAIT)
            self.note_sent(n, since)
            self.spend("wait")
            action = {"kind": "tick", "n": n, "dt": WAIT, "long": True}
        elif kind == "announce":
            since = len(net.tx["d"])
            net.announce()
            self.note_sent("d", since)
            self.spend("ids")
            action = {"kind": "announce"}
        elif kind == "clock":
            net.call("d", "tick", 1.0)
            self.clock += 1
            self.spend("clock")
            net.step("d's clock moves on one second")
            action = {"kind": "clock"}
        elif kind == "request":
            n = op[1]
            since = len(net.tx[n])
            net.request_path(n)
            self.note_sent(n, since)
            self.spend("pr")
            action = {"kind": "request", "n": n}
        elif kind == "crash":
            net.crash(op[1], clear=False)
            net.names[net.call(op[1], "identity")] = op[1]   # a non-transport node gets a new transport id
            self.spend("restarts")
            action = {"kind": "crash", "n": op[1]}
        elif kind == "linkfail":
            n, m = op[1], op[2]
            had_path = self.obs[n]["path"]["has"]
            since = len(net.tx[n])
            net.linkfail(n, m)
            # without a path the request goes through the stamp worker
            if not had_path:
                net.wait_sent_on_all(n, since, "a rediscovery path request", lambda p: p.is_path_request)
            self.note_sent(n, since)
            self.spend("linkfail")
            action = {"kind": "linkfail", "n": n, "m": m}
        elif kind == "save":
            net.save(op[1])
            self.spend("save")
            action = {"kind": "save", "n": op[1]}
        elif kind == "release":
            n, m = op[1], op[2]
            since = net.release(n, m)
            self.note_sent(n, since)
            action = {"kind": "release", "n": n, "m": m}
        elif kind == "expire":
            net.call(op[1], "expire_path", net.dest)
            net.step(f"{op[1]} expires its path")
            self.spend("expire")
            action = {"kind": "expire", "n": op[1]}
        self.write(action)

    def run(self, steps):
        try:
            self.write({"kind": "start", "modes": sorted([n, m, mode] for (n, m), mode in self.modes.items()),
                        "capped": sorted(self.capped), "features": FEATURES})
            for _ in range(steps):
                self.step()
        except Exception:
            self.net.keep_logs(self.out.name.rsplit(".", 1)[0] + "-logs")
            raise
        finally:
            self.out.close()
            self.net.close()


def main(argv):
    topology, seed, out = argv[0], int(argv[1]), argv[2]
    steps = int(argv[3]) if len(argv) > 3 else 70
    Fuzz(topology, seed, out, log=print).run(steps)


if __name__ == "__main__":
    main(sys.argv[1:])
