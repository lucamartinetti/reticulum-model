"""One Reticulum instance, run from the reference source, under the harness's control.

Runs in its own process (Reticulum's Transport is process-global). The
coordinator (harness/net.py) talks to it over a multiprocessing pipe:

- packets this instance transmits are reported as ("tx", medium, raw);
- nothing arrives unless the coordinator delivers it ("deliver");
- Transport.jobs() (announce rebroadcasts and retries, path request
  answers, path culling, link timeouts) runs only on "tick", which first moves
  this instance's clock forward. The threads it starts to send announces and
  path requests are joined before the tick returns.

What is changed from a normal start, and why:

- time.time() in RNS modules reads a clock the coordinator can move forward
  (real time plus an offset), so timers fire when the scenario says;
- Transport.jobloop runs jobs() on demand instead of every 250 ms;
- Transport.USE_INBOUND_QUEUE = False: a delivered packet is processed before
  "deliver" returns (the reference has this switch; the code that runs is the
  same _inbound());
- interfaces are harness interfaces at 10 Mbit/s with ingress control off and
  no announce rate target, as the model has neither (see README).

The routing code itself is the reference, unchanged.
"""

import os
import sys
import threading
import time as _time
import traceback


class _Clock:
    offset = 0.0
    frozen = None      # a fixed start time: the clock only moves on "tick"


class _TimeShim:
    """Stands in for the time module inside RNS: same functions, movable time()."""

    def __getattr__(self, name):
        return getattr(_time, name)

    @staticmethod
    def time():
        base = _time.time() if _Clock.frozen is None else _Clock.frozen
        return base + _Clock.offset


def main(conn, spec):
    sys.path.insert(0, spec["ref"])
    cov = None
    if spec.get("coverage"):
        # Which lines of the reference code this instance runs (lost if it
        # is killed: a crash step ends that part of the record).
        import coverage
        rns = os.path.join(spec["ref"], "RNS")
        cov = coverage.Coverage(data_file=spec["coverage"], data_suffix=True, branch=True,
                                concurrency=["thread"],
                                include=[os.path.join(rns, "Transport.py"),
                                         os.path.join(rns, "Interfaces", "Interface.py"),
                                         os.path.join(rns, "Storage.py")])
        cov.start()
    _Clock.frozen = spec.get("frozen")
    send_lock = threading.Lock()

    def send(msg):
        with send_lock:
            conn.send(msg)

    import RNS
    import RNS.Interfaces.Interface as IfaceMod

    shim = _TimeShim()
    for modname in ("RNS.Transport", "RNS.Destination", "RNS.Identity", "RNS.Packet",
                    "RNS.Link", "RNS.Interfaces.Interface", "RNS.Reticulum"):
        mod = sys.modules.get(modname)
        if mod is not None and hasattr(mod, "time"):
            mod.time = shim

    TM = sys.modules["RNS.Transport"]
    T = TM.Transport
    IDX_PT_NEXT_HOP, IDX_PT_HOPS, IDX_PT_EXPIRES = TM.IDX_PT_NEXT_HOP, TM.IDX_PT_HOPS, TM.IDX_PT_EXPIRES
    IDX_PT_RANDBLOBS, IDX_PT_RVCD_IF, IDX_PT_PACKET = TM.IDX_PT_RANDBLOBS, TM.IDX_PT_RVCD_IF, TM.IDX_PT_PACKET
    IDX_AT_RETRIES, IDX_AT_HOPS, IDX_AT_PACKET = TM.IDX_AT_RETRIES, TM.IDX_AT_HOPS, TM.IDX_AT_PACKET
    IDX_AT_LCL_RBRD, IDX_AT_BLCK_RBRD = TM.IDX_AT_LCL_RBRD, TM.IDX_AT_BLCK_RBRD
    IDX_AT_ATTCHD_IF, IDX_AT_DEDUP_IFS = TM.IDX_AT_ATTCHD_IF, TM.IDX_AT_DEDUP_IFS
    T.USE_INBOUND_QUEUE = False

    # The announce queue on a slow interface is let out by threading.Timer
    # (Transport.py:1866, Interface.py:493). Here only the "release" step
    # lets it out, so the scenario decides when.
    class _FakeTimer:
        def __init__(self, interval, fn, *args, **kwargs):
            self.fn = fn

        def start(self):
            pass

        def cancel(self):
            pass

    class _ThreadingShim:
        Timer = _FakeTimer

        def __getattr__(self, name):
            return getattr(threading, name)

    TM.threading = _ThreadingShim()
    IfaceMod.threading = _ThreadingShim()
    MODES = {"full": IfaceMod.Interface.MODE_FULL, "ap": IfaceMod.Interface.MODE_ACCESS_POINT,
             "gateway": IfaceMod.Interface.MODE_GATEWAY, "roaming": IfaceMod.Interface.MODE_ROAMING,
             "boundary": IfaceMod.Interface.MODE_BOUNDARY}

    go, done = threading.Event(), threading.Event()

    def gated_jobloop():
        while True:
            go.wait()
            go.clear()
            before = set(threading.enumerate())
            try:
                T.jobs()
            finally:
                # jobs() sends announces and rediscovery path requests on
                # threads of their own (daemon, as the job loop is); wait for
                # them, but not for the long-lived stamp worker.
                for t in set(threading.enumerate()) - before:
                    if t is not T.stamper_thread:
                        t.join(15)
                done.set()

    T.jobloop = gated_jobloop

    cfgdir = spec["dir"]
    os.makedirs(cfgdir, exist_ok=True)
    with open(os.path.join(cfgdir, "config"), "w") as f:
        f.write("[reticulum]\n"
                f"  enable_transport = {'Yes' if spec['transport'] else 'No'}\n"
                "  share_instance = No\n"
                "  panic_on_interface_error = No\n\n"
                "[logging]\n  loglevel = 7\n\n[interfaces]\n")
    class HarnessInterface(IfaceMod.Interface):
        def __init__(self, medium, shared, capped):
            super().__init__()
            self.owner = T
            self.name = medium
            self.IN = True
            self.OUT = True
            self.online = True
            # a capped medium is slow enough for the announce cap to matter
            self.bitrate = 1_000 if capped else 10_000_000
            self.HW_MTU = 1064
            self.shared_medium = shared
            self.ingress_control = False

        def process_outgoing(self, data):
            self.txb += len(data)
            send(("tx", self.name, bytes(data)))

        def receive(self, data):
            self.rxb += len(data)
            self.owner.inbound(data, self)

        def __str__(self):
            return f"HarnessInterface[{self.name}]"

    # Interfaces are added before Transport.start, as from a config file, so
    # that a saved path table finds them when it is loaded (:556-620). They
    # need the Reticulum instance, which exists by then.
    ifaces = {}
    rate = spec.get("rate") if spec["transport"] else None
    orig_start = T.start

    def start(owner):
        for medium, shared, mode, capped in spec["media"]:
            iface = HarnessInterface(medium, shared, capped)
            kw = {}
            if rate:
                kw = dict(announce_rate_target=rate[0], announce_rate_grace=rate[1], announce_rate_penalty=rate[2])
            owner._add_interface(iface, mode=MODES[mode], **kw)
            ifaces[medium] = iface
        orig_start(owner)

    T.start = start
    reticulum = RNS.Reticulum(configdir=cfgdir, loglevel=RNS.LOG_EXTREME, logdest=RNS.LOG_FILE)

    dest = None
    if spec.get("hosts_dest"):
        ident_path = os.path.join(cfgdir, "dest_identity")
        ident = RNS.Identity.from_file(ident_path) if os.path.exists(ident_path) else RNS.Identity()
        ident.to_file(ident_path)
        dest = RNS.Destination(ident, RNS.Destination.IN, RNS.Destination.SINGLE, "harness", "dest")

    def out_destination(h):
        identity = RNS.Identity.recall(bytes.fromhex(h))
        if identity is None:
            raise RuntimeError("destination identity not known here")
        return RNS.Destination(identity, RNS.Destination.OUT, RNS.Destination.SINGLE, "harness", "dest")

    def emitted(packet):
        return int.from_bytes(packet.data[84 - 5:84], "big")

    def state(h):
        dh = bytes.fromhex(h)
        now = shim.time()
        pe = T.path_table.get(dh)
        at = T.announce_table.get(dh)
        held = T.held_announces.get(dh)

        def at_view(e):
            return None if e is None else {
                "hops": e[4], "retries": e[2], "heard": e[6], "path_response": e[7],
                "emitted": emitted(e[5]), "blob": e[5].data[74:84].hex()}

        return {
            "path": None if pe is None else {
                "next_hop": pe[1].hex(), "hops": pe[2], "expires_in": round(pe[3] - now, 1),
                "blobs": [[b.hex(), int.from_bytes(b[5:10], "big")] for b in pe[4]],
                "iface": pe[5].name, "unresponsive": T.path_states.get(dh) == T.STATE_UNRESPONSIVE},
            "announce_table": at_view(at),
            "held": at_view(held),
            "path_request_pending": dh in T.path_requests,
            "link_table": len(T.link_table),
        }

    def entry_view(e):
        """An announce table or held entry, in the model's terms."""
        if e is None:
            return None
        pkt = e[IDX_AT_PACKET]
        return {"blob": pkt.data[74:84].hex(), "ctx": "pr" if pkt.context == RNS.Packet.PATH_RESPONSE else "none",
                "hops": e[IDX_AT_HOPS], "retries": e[IDX_AT_RETRIES], "lclrb": e[IDX_AT_LCL_RBRD],
                "block": bool(e[IDX_AT_BLCK_RBRD]),
                "attached": e[IDX_AT_ATTCHD_IF].name if e[IDX_AT_ATTCHD_IF] is not None else "",
                "dedup": sorted(i.name for i in (e[IDX_AT_DEDUP_IFS] or []))}

    def observe(h):
        """Everything the model has for one destination, read from the real tables."""
        dh = bytes.fromhex(h)
        now = shim.time()
        pe = T.path_table.get(dh)
        path = None
        if pe is not None:
            cached = T.get_cached_packet(pe[IDX_PT_PACKET], packet_type="announce")
            if cached is not None and not cached.unpack():
                cached = None
            path = {"nh": pe[IDX_PT_NEXT_HOP].hex(), "hops": pe[IDX_PT_HOPS],
                    "blobs": [b.hex() for b in pe[IDX_PT_RANDBLOBS]],
                    "pblob": cached.data[74:84].hex() if cached else "",
                    "pctx": ("pr" if cached.context == RNS.Packet.PATH_RESPONSE else "none") if cached else "",
                    "med": pe[IDX_PT_RVCD_IF].name if pe[IDX_PT_RVCD_IF] is not None else "",
                    "unresp": T.path_states.get(dh) == T.STATE_UNRESPONSIVE,
                    "expired": pe[IDX_PT_EXPIRES] <= now}
        tags = sorted(t[16:].hex() for t in T.discovery_pr_tags if t[:16] == dh)
        art = T.announce_rate_table
        slot = art._index.get(dh)
        capq = {}
        for medium, iface in ifaces.items():
            for e in iface.announce_queue:
                if e["destination"] == dh:
                    capq[medium] = bytes(e["raw"]).hex()
        disc = T.discovery_path_requests.get(dh)
        return {"path": path, "at": entry_view(T.announce_table.get(dh)),
                "rblk": slot is not None and now <= art._blocked[slot],
                "capq": capq, "engaged": bool(disc and disc["engaged"]),
                "held": entry_view(T.held_announces.get(dh)),
                "prp": dh in T.path_requests, "tags": tags,
                "inflight": dh in T.inflight_path_requests,
                "disc": sorted(i.name for i in T.discovery_path_requests.get(dh, {}).get("requesting_interfaces", [])),
                "now": now}

    def tick(dt):
        _Clock.offset += dt
        done.clear()
        go.set()
        if not done.wait(30):
            raise RuntimeError("jobs() did not finish")
        return round(shim.time(), 3)

    def align(fraction):
        now = shim.time()
        _Clock.offset += (fraction - (now % 1.0)) % 1.0
        return round(shim.time(), 3)

    def linkfail(h, medium):
        """A link request for h came in on medium, went on, and was never proved.

        A link table entry as Transport.inbound makes it (:2467), with the
        proof timeout already past and the initiator one hop away; the next
        jobs() run takes the stale-link branch (:1103-1176)."""
        dh = bytes.fromhex(h)
        now = shim.time()
        pe = T.path_table.get(dh)
        nh_if = pe[IDX_PT_RVCD_IF] if pe is not None else ifaces[medium]
        nh = pe[IDX_PT_NEXT_HOP] if pe is not None else dh
        hops = pe[IDX_PT_HOPS] if pe is not None else 1
        entry = [now, nh, nh_if, hops, ifaces[medium], 1, dh, False, now - 1, 0]
        with T.link_table_lock:
            T.link_table[os.urandom(16)] = entry

    def save():
        """The path table as the periodic save writes it. Cached announces
        and known identities reach the disk every 15 and 10 s (:1064-1072);
        flush them first, as if that much time had passed."""
        if T.announce_cache is not None:
            T.announce_cache.flush()
        if RNS.Identity.known_destinations_store is not None:
            RNS.Identity.flush_known_destinations()
        T.save_path_table()

    def burst(medium):
        """Ingress control on, and the interface in a burst, as if a flood of
        announces for other new destinations had just come in on it
        (Interface.should_ingress_limit). Announces for unknown destinations
        are held from now on; held ones are released, one every 5 s, once
        the burst penalty (15 s) is over."""
        iface = ifaces[medium]
        now = shim.time()
        iface.ingress_control = True
        iface.ic_burst_active = True
        iface.ic_burst_activated = now
        iface.ic_burst_sustained = now
        iface.ic_held_release = now + iface.ic_burst_penalty
        iface.ia_freq_deque.extend([now - 120, now - 110])

    handlers = {
        "deliver": lambda medium, raw: ifaces[medium].receive(raw),
        "burst": burst,
        "held": lambda medium: len(ifaces[medium].held_announces),
        "tick": tick,
        "align": align,
        "now": lambda: shim.time(),
        "identity": lambda: T.identity.hash.hex(),
        "dest_hash": lambda: dest.hash.hex() if dest else None,
        "announce": lambda: dest.announce(),
        "request_path": lambda h: T.request_path(bytes.fromhex(h)),
        "state": state,
        "observe": observe,
        "mark_unresponsive": lambda h: T.mark_path_unresponsive(bytes.fromhex(h)),
        "expire_path": lambda h: T.expire_path(bytes.fromhex(h)),
        "linkfail": linkfail,
        "save": save,
        "release": lambda medium: ifaces[medium].process_announce_queue(),
        "send_data": lambda h: RNS.Packet(out_destination(h), b"probe").send() and None,
        "open_link": lambda h: RNS.Link(out_destination(h)) and None,
    }

    send(("ready", os.getpid()))
    while True:
        cmd, args = conn.recv()
        if cmd == "quit":
            if cov is not None:
                cov.stop()
                cov.save()
            break
        try:
            send(("reply", "ok", handlers[cmd](*args)))
        except Exception:
            send(("reply", "error", traceback.format_exc()))
    os._exit(0)
