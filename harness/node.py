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


class _TimeShim:
    """Stands in for the time module inside RNS: same functions, movable time()."""

    def __getattr__(self, name):
        return getattr(_time, name)

    @staticmethod
    def time():
        return _time.time() + _Clock.offset


def main(conn, spec):
    sys.path.insert(0, spec["ref"])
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

    T = sys.modules["RNS.Transport"].Transport
    T.USE_INBOUND_QUEUE = False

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
    reticulum = RNS.Reticulum(configdir=cfgdir, loglevel=RNS.LOG_EXTREME, logdest=RNS.LOG_FILE)

    class HarnessInterface(IfaceMod.Interface):
        def __init__(self, medium, shared):
            super().__init__()
            self.owner = T
            self.name = medium
            self.IN = True
            self.OUT = True
            self.online = True
            self.bitrate = 10_000_000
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

    ifaces = {}
    for medium, shared in spec["media"]:
        iface = HarnessInterface(medium, shared)
        reticulum._add_interface(iface, mode=IfaceMod.Interface.MODE_FULL)
        ifaces[medium] = iface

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

    handlers = {
        "deliver": lambda medium, raw: ifaces[medium].receive(raw),
        "tick": tick,
        "align": align,
        "now": lambda: shim.time(),
        "identity": lambda: T.identity.hash.hex(),
        "dest_hash": lambda: dest.hash.hex() if dest else None,
        "announce": lambda: dest.announce(),
        "request_path": lambda h: T.request_path(bytes.fromhex(h)),
        "state": state,
        "mark_unresponsive": lambda h: T.mark_path_unresponsive(bytes.fromhex(h)),
        "expire_path": lambda h: T.expire_path(bytes.fromhex(h)),
        "send_data": lambda h: RNS.Packet(out_destination(h), b"probe").send() and None,
        "open_link": lambda h: RNS.Link(out_destination(h)) and None,
    }

    send(("ready", os.getpid()))
    while True:
        cmd, args = conn.recv()
        if cmd == "quit":
            break
        try:
            send(("reply", "ok", handlers[cmd](*args)))
        except Exception:
            send(("reply", "error", traceback.format_exc()))
    os._exit(0)
