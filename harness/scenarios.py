"""Each finding in FINDINGS.md replayed on running reference instances.

A scenario follows its model counterexample step by step and ends with a
check of the real state. It returns (reproduced: bool, summary: str).
"""

from harness.net import Net, ScenarioError

LINE = {"m1": {"d", "a"}, "m2": {"a", "b"}, "m3": {"b", "c"}}
LINE_TRANSPORT = {"a", "b"}

LORA = {"p1": {"d", "a"}, "L": {"a", "b", "c"}}
LORA_TRANSPORT = {"a", "b", "c"}


DIAMOND = {"m1": {"d", "a"}, "m2": {"d", "b"}, "m3": {"a", "c"}, "m4": {"b", "c"}}
DIAMOND_TRANSPORT = {"a", "b"}


RING = {"p1": {"d", "a"}, "ab": {"a", "b"}, "bc": {"b", "c"}, "ca": {"c", "a"}}
RING_TRANSPORT = {"a", "b", "c"}


def diamond(log):
    return Net(DIAMOND, DIAMOND_TRANSPORT, "d", log=log)


def ring(log):
    return Net(RING, RING_TRANSPORT, "d", log=log)


def line(log):
    return Net(LINE, LINE_TRANSPORT, "d", log=log)


def lora(log):
    return Net(LORA, LORA_TRANSPORT, "d", shared={"L"}, log=log)


def probe(net, sender, anywhere=False):
    """Send a data packet towards d from sender and walk it hop by hop.

    anywhere: the data packet may overtake other packets in flight (else
    only the first packet in each queue is looked at)."""
    net.call(sender, "send_data", net.dest)
    hops, at = [sender], sender
    for _ in range(8):
        moved = False
        for (s, m, r), q in list(net.chan.items()):
            if s == at and q:
                pkts = net.pending(s, m, r)
                idx = [i for i, p in enumerate(pkts) if p.ptype == 0 and p.dest.hex() == net.dest]
                if not anywhere:
                    idx = idx[:1] if idx and idx[0] == 0 else []
                if idx:
                    pkt = pkts[idx[0]]
                    if pkt.tid is not None and net.name(pkt.tid) != r:
                        with net.lock:
                            del net.chan[(s, m, r)][idx[0]]   # addressed to someone else on the medium
                        continue
                    net.deliver_at(s, m, r, idx[0])
                    hops.append(r)
                    at, moved = r, True
                    break
        if not moved or at == net.dest_node:
            break
    return hops


# --------------------------------------------------------------------------

def has_blob(net, n, pkt):
    st = net.state(n)["path"]
    return st is not None and any(b[0] == pkt.blob.hex() for b in st["blobs"])


def f1_same_second(log, control=False):
    """F1: a path response and an announce from the same second: the announce stops at the first node."""
    net = line(log)
    try:
        warm = net.announce()                       # makes the destination's stamp once
        net.lose("d", "m1", "a")
        net.step(f"(the warm-up announce {net.label(warm.blob)} is lost, so nobody knows d yet)")
        net.request_path("a")
        net.call("d", "align", 0.05)                # start of a second on d's clock
        net.deliver("a", "m1", "d")                 # d answers at once
        if control:
            net.call("d", "tick", 1.0)
            net.step("(control: d's clock moves to the next second before it announces)")
        bc = net.announce()
        pr = net.pending("d", "m1", "a")[0]
        same = pr.emitted == bc.emitted
        net.step(f"path response emitted at {pr.emitted}, announce at {bc.emitted}: "
                 f"{'same second' if same else 'different seconds'}")
        if same == control:
            raise ScenarioError("clock did not land as planned, run again")
        net.deliver_all("d", "m1", "a")
        sent = net.tick("a") + net.tick("a", 6)
        net.deliver_all("a", "m2", "b")
        net.show_routes()
        passed_on = any(p.is_announce and p.blob == bc.blob for _, p in sent)
        b_knows = net.route("b") is not None
        if control:
            return passed_on and b_knows, f"control: a passed the announce on: {passed_on}; b has a path: {b_knows}"
        return (not passed_on and not b_knows,
                f"a has a path from the path response, dropped the same-second announce and passed nothing on; "
                f"b has a path: {b_knows}")
    finally:
        net.close()


def f2_held(log, control=False):
    """F2: a path request answered while the announce waits: the announce stops at the requester."""
    net = line(log)
    try:
        ann = net.announce()
        net.deliver("d", "m1", "a")
        st = net.state("a")["announce_table"]
        net.step(f"a waits to pass it on: announce table hops={st['hops']} retries={st['retries']}")
        if not control:
            net.request_path("b")
            net.deliver("b", "m2", "a")
            st = net.state("a")
            net.step(f"a answers with a path response and holds the announce: "
                     f"held={'yes' if st['held'] else 'no'}")
            net.deliver_all("b", "m3", "c")
        for dt in (1, 1, 6):
            net.tick("a", dt)
            net.deliver_all("a", "m2", "b")
            net.deliver_all("a", "m1", "d")
        b_sent = net.tick("b") + net.tick("b", 6)
        net.deliver_all("b", "m3", "c")
        net.show_routes()
        b_passed = any(p.is_announce and p.blob == ann.blob and not p.is_path_response for _, p in b_sent)
        c_knows = net.route("c") is not None
        if control:
            return b_passed and c_knows, f"control: b passed the announce on: {b_passed}; c has a path: {c_knows}"
        return (has_blob(net, "b", ann) and not b_passed and not c_knows,
                f"b got the announce (path response, then the held broadcast) but never passed it on; "
                f"c has a path: {c_knows}")
    finally:
        net.close()


def f4_foreign_cancel(log, control=False):
    """F4: an older announce cancels the retry of a newer one."""
    net = line(log)
    try:
        old = net.announce()
        net.deliver("d", "m1", "a")
        net.tick("a")
        net.call("d", "tick", 1.0)
        new = net.announce()
        net.deliver("d", "m1", "a")
        net.deliver("a", "m2", "b")                 # b gets the older one
        net.tick("a")                               # a sends the newer one once
        net.tick("b")                               # b passes the older one on
        if not control:
            net.deliver("b", "m2", "a")             # a hears the older one at one hop more
        st = net.state("a")["announce_table"]
        net.step("a's pending retry of the newer announce: " + ("still there" if st else "GONE"))
        net.lose("a", "m2", "b")                    # the first copy of the newer one is lost
        sent = net.tick("a", 6)
        net.deliver_all("a", "m2", "b")
        retried = any(p.is_announce and p.blob == new.blob for _, p in sent)
        b_new = has_blob(net, "b", new)
        net.step(f"b has the newer announce: {b_new}")
        if control:
            return retried and b_new, f"control: a retried the newer announce: {retried}; b has it: {b_new}"
        return (not retried and not b_new,
                "the older announce ended a's retry of the newer one; with its first copy lost, b keeps the older one")
    finally:
        net.close()


def f3_unresponsive(log, control=False):
    """F3: a path marked unresponsive (a link request that timed out) takes back its own announce: loop."""
    net = line(log)
    try:
        net.announce()
        net.deliver("d", "m1", "a")
        net.tick("a")
        net.deliver("a", "m2", "b")
        net.deliver_all("a", "m1", "d")
        net.tick("b")                               # b passes it on (first copy)
        net.deliver("b", "m3", "c")
        net.deliver("b", "m2", "a")                 # a hears it passed on
        net.step("c opens a link to d")
        since = len(net.tx["c"])
        net.call("c", "open_link", net.dest)
        net.wait_tx("c", lambda p: p.ptype == 2, "a link request", since)
        net.deliver("c", "m3", "b")                 # b forwards it to a
        net.tick("b", 6)                            # b's retry of the announce is due; it queues behind the link request
        net.deliver("b", "m2", "a")                 # the link request first (FIFO)
        net.deliver_all("b", "m3", "c")
        if control:
            net.deliver("b", "m2", "a")             # control: b's retry arrives before the timeout
        net.deliver("a", "m1", "d")                 # a forwards it to d
        net.step("d goes out of reach for a while: its link proof and anything sent to it are lost")
        net.lose("d", "m1", "a")
        sent = net.tick("a", 8)                     # a's link table entry times out
        st = net.state("a")["path"]
        asked = [m for m, p in sent if p.is_path_request]
        net.step(f"a's path is marked unresponsive: {st['unresponsive']}; "
                 f"a asks for a path again on: {', '.join(asked) or 'nothing'}")
        if not st["unresponsive"]:
            return False, "a did not mark its path unresponsive"
        while net.pending("a", "m1", "d"):
            net.lose("a", "m1", "d")
        if not control:
            net.deliver("b", "m2", "a")             # b's retry of the same announce arrives late
        net.show_routes()
        loop = net.loop()
        if control:
            return loop is None, f"control: loop: {loop}; paths {net.routes()}"
        if not loop:
            return False, "no loop: " + str(net.routes())
        walk = probe(net, "b")
        net.step("a packet for d from b goes " + " -> ".join(walk) + " and is dropped")
        return True, f"loop {' -> '.join(loop + [loop[0]])}; probe went {' -> '.join(walk)}"
    finally:
        net.close()


def f5_restart(log):
    """F5: after a crash a node takes back its own announce from downstream (by design)."""
    net = line(log)
    try:
        net.announce()
        net.deliver("d", "m1", "a")
        net.tick("a")
        net.deliver("a", "m2", "b")
        net.crash("a")
        net.tick("b")
        net.deliver("b", "m2", "a")
        net.show_routes()
        loop = net.loop()
        if not loop:
            return False, "no loop: " + str(net.routes())
        walk = probe(net, "b")
        net.step("a packet for d from b goes " + " -> ".join(walk) + " and is dropped")
        return True, f"loop {' -> '.join(loop + [loop[0]])}; probe went {' -> '.join(walk)}"
    finally:
        net.close()


def f6_overheard(log, control=False):
    """F6: on a shared channel the responder's own next hop overhears a path response: loop."""
    net = lora(log)
    try:
        net.request_path("b")
        net.announce()
        net.deliver("d", "p1", "a")
        net.tick("a")
        net.deliver("a", "L", "c")                  # c learns d through a (b misses it)
        net.deliver("b", "L", "c")                  # b's path request reaches c, which answers it
        st = net.state("c")
        net.step(f"c answers b from its table (held announce: {'yes' if st['held'] else 'no'})")
        if not control:
            net.crash("a")
        sent = net.tick("c")
        if not any(p.is_path_response for _, p in sent):
            return False, "c sent no path response"
        while net.pending("b", "L", "a"):
            net.lose("b", "L", "a")                 # a's own copy of b's request plays no part here
        net.deliver("c", "L", "a")                  # a overhears the answer meant for b
        net.show_routes()
        loop = net.loop()
        if control:
            return loop is None, f"control: loop: {loop}; paths {net.routes()}"
        if not loop:
            return False, "no loop: " + str(net.routes())
        return True, f"loop {' -> '.join(loop + [loop[0]])}: a took c's path response to b"
    finally:
        net.close()


def f7_leaf_answers(log, control=False):
    """F7: a leaf holding batched path requests answers them itself: black hole."""
    net = diamond(log)
    try:
        ann = net.announce()                        # d's announce goes to a and b; b's copy is slow
        net.deliver("d", "m1", "a")
        net.request_path("b")                       # b asks twice (a retry, or a rediscovery)
        net.deliver("b", "m4", "c")                 # c (not a transport node) has no path: in flight
        if not control:
            net.request_path("b")
            net.deliver("b", "m4", "c")             # the second request waits at c for an announce
        st = net.call("c", "observe", net.dest)
        net.step(f"c waits with requests from {st['disc'] or 'nobody'}")
        net.tick("a", 6.0)                          # a passes d's announce on, to c
        net.deliver("a", "m3", "c")
        while net.pending("c", "m4", "b"):
            net.deliver("c", "m4", "b")             # c's answer, if any, reaches b
        net.deliver("d", "m2", "b")                 # now d's own announce reaches b
        net.show_routes()
        route = net.route("b")
        hops = probe(net, "b", anywhere=True)
        net.step(f"a packet for d from b goes {' -> '.join(hops)}")
        stuck = route is not None and route[0] == "c" and hops[-1] != "d"
        if control:
            return not stuck and hops[-1] == "d", f"control: b's path {route}, data {hops}"
        if not stuck:
            return False, f"b's path {route}, data {hops}"
        return True, (f"b's path is via c, which does not forward: data goes {' -> '.join(hops)} and stops; "
                      f"d's own announce {net.label(ann.blob)} was rejected as already seen")
    finally:
        net.close()


def f8_ingress_held(log, control=False):
    """F8: an announce held by ingress control is dropped once a path response arrives: it stops there."""
    net = line(log)
    try:
        net.call("a", "burst", "m1")
        net.step("a's interface to d is in an ingress burst (announces for new destinations are held)")
        ann = net.announce()
        net.deliver("d", "m1", "a")
        net.step(f"a holds the announce: held={net.call('a', 'held', 'm1')}, a has a path: {net.route('a') is not None}")
        net.call("d", "tick", 1.0)
        if not control:
            net.request_path("a")
            net.deliver_all("a", "m1", "d")
            net.deliver_all("d", "m1", "a")
            net.step(f"a took the path response: a has a path: {net.route('a') is not None}")
            net.deliver_all("a", "m2", "b")
        for _ in range(6):
            net.tick("a", 10.0)
            net.deliver_all("a", "m2", "b")
            net.deliver_all("a", "m1", "d")
            net.tick("b", 6.0)
            net.deliver_all("b", "m3", "c")
            net.deliver_all("b", "m2", "a")
        held = net.call("a", "held", "m1")
        net.show_routes()
        b_knows, c_knows = net.route("b") is not None, net.route("c") is not None
        if control:
            return (has_blob(net, "b", ann) and c_knows,
                    f"control: the held announce was released and passed on: b has it: {has_blob(net, 'b', ann)}; "
                    f"c has a path: {c_knows}")
        return (net.route("a") is not None and held == 0 and not b_knows and not c_knows,
                f"a dropped the held announce (held now {held}) because its path response is newer; "
                f"b has a path: {b_knows}, c has a path: {c_knows}")
    finally:
        net.close()


def f9_second_request(log, control=False):
    """F9: a second path request overwrites the held announce: it is never passed on."""
    net = ring(log)
    try:
        ann = net.announce()
        net.deliver("d", "p1", "a")
        st = net.state("a")["announce_table"]
        net.step(f"a waits to pass it on: announce table hops={st['hops']} retries={st['retries']}")
        net.request_path("c")
        if not control:
            net.request_path("c")
        net.deliver_all("c", "ca", "a")
        st = net.state("a")
        net.step(f"a answers c and holds an entry: held={'nothing' if not st['held'] else ('the first answer' if st['held']['path_response'] else 'the broadcast')}")
        net.deliver_all("c", "bc", "b")
        a_sent = []
        for dt in (1, 1, 6, 6):
            a_sent += net.tick("a", dt)
            net.deliver_all("a", "ca", "c")
            net.deliver_all("a", "ab", "b")
            net.deliver_all("a", "p1", "d")
        net.show_routes()
        bcast = any(p.is_announce and p.blob == ann.blob and not p.is_path_response for _, p in a_sent)
        b_knows = net.route("b") is not None
        if control:
            return bcast and b_knows, f"control: a passed the announce on: {bcast}; b has a path: {b_knows}"
        return (not bcast and not b_knows,
                f"a answered c twice and never passed the announce on; b has a path: {b_knows}")
    finally:
        net.close()


SCENARIOS = {
    "F1": f1_same_second,
    "F1-control": lambda log: f1_same_second(log, control=True),
    "F2": f2_held,
    "F2-control": lambda log: f2_held(log, control=True),
    "F3": f3_unresponsive,
    "F3-control": lambda log: f3_unresponsive(log, control=True),
    "F4": f4_foreign_cancel,
    "F4-control": lambda log: f4_foreign_cancel(log, control=True),
    "F5": f5_restart,
    "F6": f6_overheard,
    "F6-control": lambda log: f6_overheard(log, control=True),
    "F7": f7_leaf_answers,
    "F7-control": lambda log: f7_leaf_answers(log, control=True),
    "F8": f8_ingress_held,
    "F8-control": lambda log: f8_ingress_held(log, control=True),
    "F9": f9_second_request,
    "F9-control": lambda log: f9_second_request(log, control=True),
}
