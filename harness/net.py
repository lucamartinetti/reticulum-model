"""Coordinator: real Reticulum instances on simulated media, every step chosen by a scenario.

Packets wait in one first-in-first-out queue per sender, medium and receiver,
as in the model (specs/Routing.tla), until the scenario delivers or drops the
head of a queue. Each step is logged in words.
"""

import collections
import multiprocessing as mp
import os
import queue
import shutil
import signal
import tempfile
import threading
import time

from harness import node as node_module

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.join(ROOT, "ref", "Reticulum")

PT_DATA, PT_ANNOUNCE, PT_LINKREQUEST, PT_PROOF = 0, 1, 2, 3
CTX_PATH_RESPONSE, CTX_LRPROOF = 0x0B, 0xFF
DT_PLAIN = 2


class ScenarioError(Exception):
    pass


class Packet:
    """Just enough of the wire format to say what a packet is."""

    def __init__(self, raw):
        self.raw = raw
        flags = raw[0]
        self.hops = raw[1]
        self.header2 = (flags >> 6) & 1
        self.dest_type = (flags >> 2) & 0b11
        self.ptype = flags & 0b11
        if self.header2:
            self.tid, self.dest, self.ctx, self.data = raw[2:18], raw[18:34], raw[34], raw[35:]
        else:
            self.tid, self.dest, self.ctx, self.data = None, raw[2:18], raw[18], raw[19:]

    @property
    def is_announce(self):
        return self.ptype == PT_ANNOUNCE

    @property
    def is_path_response(self):
        return self.is_announce and self.ctx == CTX_PATH_RESPONSE

    @property
    def is_path_request(self):
        return self.ptype == PT_DATA and self.dest_type == DT_PLAIN and len(self.data) >= 48

    @property
    def tag(self):
        return self.data[32:48]

    @property
    def blob(self):
        return self.data[74:84]

    @property
    def emitted(self):
        return int.from_bytes(self.data[79:84], "big")


class Net:
    def __init__(self, media, transport, dest, shared=(), log=print, frozen=None, modes=None, capped=(),
                 rate=None):
        """modes: {(node, medium): mode} for interfaces not in mode "full";
        capped: slow media, where the announce cap queues announces (let out
        only by release()); rate: (target, grace, penalty) of the announce
        rate limit on transport nodes, or None for none."""
        self.media = {m: set(ns) for m, ns in media.items()}
        self.modes = dict(modes or {})
        self.capped = set(capped)
        self.rate = rate
        self.nodes = sorted(set().union(*self.media.values()))
        self.transport = set(transport)
        self.shared = set(shared)
        self.dest_node = dest
        self.log = log
        self.frozen = frozen                           # fixed start time for every clock, or None
        self.workdir = tempfile.mkdtemp(prefix="rns-harness-")
        self.chan = collections.defaultdict(collections.deque)
        self.tx = collections.defaultdict(list)       # node -> [(medium, Packet)]
        self.lock = threading.Condition()
        self.procs, self.conns, self.replies = {}, {}, {}
        self.names = {}                                # transport id hex -> node name
        self.blobs = {}                                # blob hex -> label "#n"
        self.ctx = mp.get_context("spawn")
        for n in self.nodes:
            self._spawn(n)
        for n in self.nodes:
            self.names[self.call(n, "identity")] = n
        self.dest = self.call(dest, "dest_hash")
        self.names[self.dest] = dest

    # -- processes ---------------------------------------------------------

    def _spawn(self, n, frozen=None):
        parent, child = self.ctx.Pipe()
        spec = {"name": n, "ref": REF, "dir": os.path.join(self.workdir, n),
                "transport": n in self.transport, "hosts_dest": n == self.dest_node, "frozen": frozen or self.frozen,
                "rate": self.rate, "coverage": os.environ.get("HARNESS_COVERAGE"),
                "media": [(m, m in self.shared, self.modes.get((n, m), "full"), m in self.capped)
                          for m in sorted(self.media) if n in self.media[m]]}
        p = self.ctx.Process(target=node_module.main, args=(child, spec), daemon=False)
        p.start()
        self.procs[n], self.conns[n], self.replies[n] = p, parent, queue.Queue()
        threading.Thread(target=self._reader, args=(n, parent), daemon=True).start()
        self.replies[n].get(timeout=60)                # "ready"

    def _reader(self, n, conn):
        while True:
            try:
                msg = conn.recv()
            except (EOFError, OSError):
                return
            if msg[0] == "tx":
                _, medium, raw = msg
                pkt = Packet(raw)
                with self.lock:
                    self.tx[n].append((medium, pkt))
                    for r in sorted(self.media[medium] - {n}):
                        self.chan[(n, medium, r)].append(raw)
                    self.lock.notify_all()
            else:
                self.replies[n].put(msg)

    def call(self, n, cmd, *args, timeout=60):
        self.conns[n].send((cmd, args))
        msg = self.replies[n].get(timeout=timeout)
        if msg[1] == "error":
            raise ScenarioError(f"{n} {cmd}: {msg[2]}")
        return msg[2] if len(msg) > 2 else None

    def crash(self, n, clear=True):
        """Kill without a clean shutdown (tables not saved), start again with the same identity.

        clear: also drop the packets in flight to and from it (as the
        scenarios do); without it they stay, as in the model."""
        # a frozen clock starts again where it was, not at the network's start
        now = self.call(n, "now") if self.frozen is not None else None
        os.kill(self.procs[n].pid, signal.SIGKILL)
        self.procs[n].join(10)
        if clear:
            with self.lock:
                for key in [k for k in self.chan if k[2] == n or k[0] == n]:
                    self.chan[key].clear()
        self._spawn(n, frozen=now)
        self.step(f"{n} crashes and starts again (path table lost, identity kept)")

    def linkfail(self, n, m, dt=21.0):
        """A link request for the destination came to n on m and was never
        proved; n's jobs() then run, after the 20 s path request throttle."""
        self.call(n, "linkfail", self.dest, m)
        self.tick(n, dt)

    def save(self, n):
        self.call(n, "save")
        self.step(f"{n} saves its path table")

    def release(self, n, m):
        since = len(self.tx[n])
        self.call(n, "release", m)
        self.step(f"{n} lets out the announce queued on {m}")
        return since

    def close(self):
        for n in self.nodes:
            try:
                self.conns[n].send(("quit", ()))
            except Exception:
                pass
        for p in self.procs.values():
            p.join(30)                              # time to write coverage data, if recorded
            if p.is_alive():
                p.kill()

    def keep_logs(self, target):
        shutil.rmtree(target, ignore_errors=True)
        os.makedirs(target, exist_ok=True)
        for n in self.nodes:
            src = os.path.join(self.workdir, n, "logfile")
            if os.path.exists(src):
                shutil.copy(src, os.path.join(target, f"{n}.log"))

    # -- describing --------------------------------------------------------

    def name(self, h):
        if isinstance(h, bytes):
            h = h.hex()
        return self.names.get(h, h[:8])

    def label(self, blob):
        h = blob.hex()
        if h not in self.blobs:
            self.blobs[h] = f"#{len(self.blobs) + 1}"
        return self.blobs[h]

    def describe(self, pkt):
        if pkt.is_announce:
            via = f" via {self.name(pkt.tid)}" if pkt.tid else ""
            pr = " (path response)" if pkt.is_path_response else ""
            return f"announce {self.label(pkt.blob)} em={pkt.emitted} hops={pkt.hops}{via}{pr}"
        if pkt.is_path_request:
            return f"path request from {self.name(pkt.data[16:32])}"
        kinds = {PT_DATA: "data", PT_LINKREQUEST: "link request", PT_PROOF: "proof"}
        via = f" via {self.name(pkt.tid)}" if pkt.tid else ""
        return f"{kinds.get(pkt.ptype, '?')} for {self.name(pkt.dest)}{via} hops={pkt.hops}"

    def step(self, text):
        self.log(f"  - {text}")

    # -- the network -------------------------------------------------------

    def pending(self, s, m, r):
        with self.lock:
            return [Packet(raw) for raw in self.chan[(s, m, r)]]

    def deliver(self, s, m, r):
        with self.lock:
            if not self.chan[(s, m, r)]:
                raise ScenarioError(f"nothing in flight {s}->{r} on {m}")
            raw = self.chan[(s, m, r)].popleft()
        self.step(f"{r} receives {self.describe(Packet(raw))} from {s} on {m}")
        self.call(r, "deliver", m, raw)

    def deliver_at(self, s, m, r, i):
        """Deliver the i-th packet in flight (0 = the first)."""
        with self.lock:
            raw = self.chan[(s, m, r)][i]
            del self.chan[(s, m, r)][i]
        self.step(f"{r} receives {self.describe(Packet(raw))} from {s} on {m}")
        self.call(r, "deliver", m, raw)

    def deliver_all(self, s, m, r):
        while self.pending(s, m, r):
            self.deliver(s, m, r)

    def lose(self, s, m, r, index=0):
        with self.lock:
            raw = self.chan[(s, m, r)][index]
            del self.chan[(s, m, r)][index]
        self.step(f"LOST: {self.describe(Packet(raw))} {s}->{r} on {m}")

    def tick(self, n, dt=1.0):
        """Move n's clock on and run its jobs once; log what it sent."""
        before = len(self.tx[n])
        self.call(n, "tick", dt)
        sent = self.tx[n][before:]
        what = "; ".join(f"sends {self.describe(p)} on {m}" for m, p in sent) or "sends nothing"
        self.step(f"{n} jobs (+{dt:g} s): {what}")
        return sent

    def wait_tx(self, n, pred, what, since=0, timeout=300):
        """Wait until n sends a packet matching pred (stamps are made on a worker thread)."""
        deadline = time.time() + timeout
        with self.lock:
            while True:
                for m, p in self.tx[n][since:]:
                    if pred(p):
                        return p
                left = deadline - time.time()
                if left <= 0:
                    raise ScenarioError(f"{n} did not send {what}")
                self.lock.wait(left)

    def announce(self):
        n = self.dest_node
        since = len(self.tx[n])
        self.call(n, "announce")
        p = self.wait_tx(n, lambda p: p.is_announce and not p.is_path_response, "its announce", since)
        self.step(f"{n} announces: {self.describe(p)}")
        return p

    def request_path(self, n):
        since = len(self.tx[n])
        self.call(n, "request_path", self.dest)
        self.wait_sent_on_all(n, since, "a path request", lambda p: p.is_path_request)
        self.step(f"{n} asks for a path to {self.dest_node}")

    def wait_sent_on_all(self, n, since, what, pred, media=None, timeout=300):
        """Wait until n has sent a packet matching pred on each of its media
        (a stamped request is sent by a worker thread, one medium after another)."""
        want = set(media if media is not None else (m for m, ns in self.media.items() if n in ns))
        deadline = time.time() + timeout
        with self.lock:
            while {m for m, p in self.tx[n][since:] if pred(p)} < want:
                left = deadline - time.time()
                if left <= 0:
                    raise ScenarioError(f"{n} did not send {what} on all of {sorted(want)}")
                self.lock.wait(left)

    def state(self, n):
        return self.call(n, "state", self.dest)

    def route(self, n):
        """(next hop name, hops) or None."""
        p = self.state(n)["path"]
        return None if p is None else (self.name(p["next_hop"]), p["hops"])

    def routes(self):
        return {n: self.route(n) for n in self.nodes if n != self.dest_node}

    def show_routes(self):
        parts = []
        for n, r in self.routes().items():
            parts.append(f"{n}: " + ("no path" if r is None else f"via {r[0]} ({r[1]} hops)"))
        self.step("paths now: " + "; ".join(parts))

    def loop(self):
        """A node whose next hops lead back to itself, or None."""
        routes = self.routes()
        for start in routes:
            seen, n = [start], start
            while routes.get(n):
                n = routes[n][0]
                if n == start:
                    return seen
                if n in seen or n == self.dest_node:
                    break
                seen.append(n)
        return None
