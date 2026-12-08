# Findings

Model: `specs/Routing.tla`. Reference: Reticulum (RNS) 1.6.1, commit `f55c0c6`.
Line numbers are `RNS/Transport.py` at that commit.

**Status:** every finding is reproduced twice:

- in the model: `scripts/check.sh specs/<check>.cfg` prints the trace shown
  under each finding;
- on the real code: `.venv/bin/python -m harness.repro <ID>` runs one
  unmodified RNS 1.6.1 instance per node and replays the same steps, with
  the harness choosing the order of deliveries, losses and timer runs (see
  [README](README.md#replaying-on-the-real-code)). Where a finding needs a
  trigger, a control run (`<ID>-control`) does the same steps without it, and
  routing works normally.

Severity was set after the real-code runs, which showed what heals each
finding. The first model marked a path unresponsive without the path request
the real code sends with the mark; that request heals F3 whenever the
destination answers, so F3 went from High to Medium. The model now sends it
too (see [COVERAGE.md](COVERAGE.md) for how the model was checked against
the code).

## Summary

| ID | Severity | What happens | Needs | Lasts until | Model check | Real code | Proposed fix in the model |
|---|---|---|---|---|---|---|---|
| F3 | Medium | Two nodes route a destination to each other | A link request through the node next to the destination goes unanswered (destination briefly out of reach, or its proof lost); a late copy of the same announce from downstream | the destination is heard again (its next announce, or an answer to a path request) | `MC_Line.unresponsive` | `F3` reproduced, `F3-control` no loop | `feasible-unresp`: passes |
| F7 | Medium | A leaf answers other nodes' path requests and becomes their next hop: black hole | A leaf (no transport) hears two path requests for a destination within 45 s; the requester takes the leaf's answer before a transport node's copy | the destination announces again | `MC_Diamond.batched` | `F7` reproduced, `F7-control` reaches d | `leaf-no-answer`: passes |
| F6 | Medium | A path response on a shared channel closes a loop through the responder | A node on the channel without a path (crash, expiry, or F3's mark) overhears an answer from a node that routes through it | the destination announces again | `MC_Lora.overheard` | `F6` reproduced, `F6-control` no loop | none yet (still loops with all fixes) |
| F2 | Medium | An announce stops at a node that asked for a path at the wrong moment | A path request reaching a neighbour while that neighbour waits to pass the announce on | the destination announces again, or nodes behind ask themselves | `MC_Line.held` | `F2` reproduced, `F2-control` passed on | `pass-on-after-pr`: passes |
| F8 | Medium | An announce held by ingress control is dropped after a path response: it stops there | An announce burst on the interface (over 10 announces a second, 3 on an interface up less than 2 hours), and a local path request for the destination while its announce is held | the destination announces again | `MC_Line.ingress` | `F8` reproduced, `F8-control` passed on | none yet |
| F1 | Low | An announce stops at the first node | The destination answers a path request and announces in the same second | as F2 | `MC_Line.same-second` | `F1` reproduced, `F1-control` passed on | `pass-on-after-pr`: passes |
| F4 | Low | An older announce cancels the retry of a newer one | Two announces of a destination in flight, and a lost packet | the destination announces again | `MC_Line.foreign-cancel` | `F4` reproduced, `F4-control` retried | `same-announce`: passes |
| F9 | Low | A second path request overwrites the held announce: it is never passed on | Two path requests with different tags reach a node within 0.4 s, while it waits to pass the destination's announce on | the destination announces again | `MC_Ring.requests` | `F9` reproduced, `F9-control` passed on | none yet |
| F5 | Design | A crashed node takes back its own announce: loop | A crash or power loss | the destination announces again | `MC_Line.restart` | `F5` reproduced | n/a |

Severity:

- **High**: happens in normal operation, with nothing lost, restarted or out
  of reach, and traffic to the destination is lost. None so far.
- **Medium**: one common event is enough (a restart, a destination out of
  reach for a few seconds, a path request at the wrong moment), and the effect
  stays until the destination announces again: a loop, so traffic to it is
  lost, or an announce that stops spreading, so nodes further on keep an old
  path or none.
- **Low**: needs a lost packet and a coincidence together, two coincidences
  together, or only weakens the recovery from lost packets.
- **Design**: how Reticulum is meant to work (no route withdrawal), listed so
  the others can be told apart from it.

Topologies:

- *Line* (`MC_Line.tla`): `d --m1-- a --m2-- b --m3-- c`, point-to-point links;
  `a` and `b` are transport nodes, `c` is a leaf, `d` hosts the destination.
- *LoRa* (`MC_Lora.tla`): `d --p1-- a`, and `a`, `b`, `c` (all transport nodes)
  on one shared channel.
- *Ring* (`MC_Ring.tla`): `d --p1-- a`, and `a`, `b`, `c` (all transport
  nodes) in a triangle of point-to-point links: two ways round.
- *Diamond* (`MC_Diamond.tla`): `d` reaches the leaf `c` two ways, through
  `a` and through `b` (transport nodes).

Sanity checks (all pass): `MC_Line.baseline`, `MC_Ring.baseline` and
`MC_Diamond.baseline` (nothing lost, expired or restarted, no path requests):
no loops, no black holes, every node learns the newest announce, and the
next announce repairs everything. The other checks and what they show are
listed in [COVERAGE.md](COVERAGE.md#model-checks).

Reading a trace: `#2 em=3` is the destination's second announce, emitted at
second 3; `via a` is the transport id in the header; `path[a]` is `a`'s path
table entry (next hop, hops, medium, the random blobs it holds); `at[a]` is
its announce table entry (`tries` = retries, `heard` = local rebroadcasts
heard).

---

## F3. A path marked unresponsive takes back its own announce: loop (Medium)

`a` is one hop from `d`. A link request through `a` is never proved, so `a`
marks its path unresponsive (:1135-1152). Then `a` hears `b`'s copy of the same
announce, which `b` got from `a`. For the same emission time, an unresponsive
path takes the announce from any neighbour at any hop count (:2675-2681). `a`
now routes to `d` through `b`, and `b` through `a`. Packets for `d` go round
once and are dropped by the duplicate filter.

What it takes on the real code:

- *The mark.* A link request through `a` goes unanswered: `d` is out of reach
  for a few seconds, or its proof is lost. This is the case the mark is
  meant for (`d` may have moved).
- *A late copy.* With the mark, `a` also asks for a path on every interface
  except the one the link request came from (:1167-1170, :4274-4296). If `d`
  answers, its path response is a new announce and replaces everything, so
  the loop stays only while `d` stays silent. After that, nobody asks again
  (every node has a path) until `d` announces.
- *Timing.* `b`'s retry of its rebroadcast comes 5.5 s after its first copy
  (:980); `a` waits at least 6 s per hop for the proof (:2439-2440,
  `Reticulum.py:143`).
  On a fast link the retry gets there first and nothing happens
  (`F3-control`). The late copy needs a delay: an announce queued behind the
  announce cap on a slow interface, or a copy from another neighbour. In the
  replay it waits in the channel behind the link request.

Proposed fix (`feasible-unresp`): an unresponsive path takes the same
announce only from a different neighbour that is strictly closer (hops no
more than the old entry's). A longer way round then needs a newer announce,
which a path request answered by the destination itself provides.

<details><summary>Counterexample (MC_Line.unresponsive)</summary>

```
 1. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@m1; clock = 2
 2. DestAnnounce: d sends announce #2 em=2 hops=0 -> a@m1; clock = 3
 3. Tick: clock = 4
 4. RecvAnn: a gets announce #1 em=1 hops=0 on m1; path[a]: via d 1h on m1 [#1@1]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 5. RecvAnn: a gets announce #2 em=2 hops=0 on m1; path[a]: via d 1h on m1 [#1@1,#2@2]; at[a]: rebroadcast #2 hops=1 tries=0 heard=0
 6. MarkUnresponsive: path[a]: via d 1h on m1 [#1@1,#2@2] UNRESP
 7. Rebroadcast: a sends announce #2 em=2 hops=1 via a -> b@m2, d@m1; at[a]: rebroadcast #2 hops=1 tries=1 heard=0
 8. RecvAnn: d gets announce #2 em=2 hops=1 via a on m1
 9. RecvAnn: b gets announce #2 em=2 hops=1 via a on m2; path[b]: via a 2h on m2 [#2@2]; at[b]: rebroadcast #2 hops=2 tries=0 heard=0
10. Rebroadcast: b sends announce #2 em=2 hops=2 via b -> a@m2, c@m3; at[b]: rebroadcast #2 hops=2 tries=1 heard=0
11. RecvAnn: a gets announce #2 em=2 hops=2 via b on m2; path[a]: via b 3h on m2 [#1@1,#2@2]

final paths: d: -; c: -; a: via b 3h on m2 [#1@1,#2@2]; b: via a 2h on m2 [#2@2]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F3` reproduces it. `F3-control`, where `b`'s retry reaches `a` before the link request times out, has no loop.

<details><summary>Real-code run (F3)</summary>

```
d announces: announce #1 em=1796655296 hops=0
a receives announce #1 em=1796655296 hops=0 from d on m1
a jobs (+1 s): sends announce #1 em=1796655296 hops=1 via a on m1; sends announce #1 em=1796655296 hops=1 via a on m2
b receives announce #1 em=1796655296 hops=1 via a from a on m2
d receives announce #1 em=1796655296 hops=1 via a from a on m1
b jobs (+1 s): sends announce #1 em=1796655296 hops=2 via b on m2; sends announce #1 em=1796655296 hops=2 via b on m3
c receives announce #1 em=1796655296 hops=2 via b from b on m3
a receives announce #1 em=1796655296 hops=2 via b from b on m2
c opens a link to d
b receives link request for d via b hops=0 from c on m3
b jobs (+6 s): sends announce #1 em=1796655296 hops=2 via b on m2; sends announce #1 em=1796655296 hops=2 via b on m3
a receives link request for d via a hops=1 from b on m2
c receives announce #1 em=1796655296 hops=2 via b from b on m3
d receives link request for d hops=2 from a on m1
d goes out of reach for a while: its link proof and anything sent to it are lost
LOST: proof for 02fbe3da hops=0 d->a on m1
a jobs (+8 s): sends path request from a on m1
a's path is marked unresponsive: True; a asks for a path again on: m1
LOST: path request from a a->d on m1
a receives announce #1 em=1796655296 hops=2 via b from b on m2
paths now: a: via b (3 hops); b: via a (2 hops); c: via b (3 hops)
a receives data for d via a hops=0 from b on m2
b receives data for d via b hops=1 from a on m2
a receives data for d via a hops=2 from b on m2
a packet for d from b goes b -> a -> b -> a and is dropped
F3: REPRODUCED (19.4 s): loop a -> b -> a; probe went b -> a -> b -> a
```
</details>

## F7. A leaf answers path requests for others: black hole (Medium)

A node without transport (a leaf: a phone, a laptop, a sensor) does not
forward packets for others (:2375). It still keeps path requests for
destinations it does not host. The first request with a new tag marks the
destination as in flight for 45 s (:2240); a leaf never answers from its
path table (:4025 needs transport), so the mark stays. Every further request
with another tag in those 45 s is batched: its interface waits in
`discovery_path_requests` (:2246-2257). When the leaf next accepts an
announce for the destination, it answers each waiting interface at once with
a path response that carries its own transport identity (:2812-2836),
transport or not. A requester that takes the answer routes through the leaf,
which drops the packets.

The answer is the announce the network already has, one hop longer. A later
copy of that same announce, even one straight from the destination, is
already in the requester's path entry, so it cannot replace it (:2621).
The black hole lasts until the destination announces again.

What it takes on the real code:

- *Two requests.* A leaf hears two path requests for the destination with
  different tags within 45 s: two nodes looking for the same destination, or
  one node asking twice (an application retrying, or a transport node's
  rediscovery after a failed link). On a shared channel every leaf in range
  hears them, and whether the leaf has a path itself does not matter.
- *The leaf's answer first.* The requester takes the leaf's answer before it
  hears the announce from a transport node: its own copy is slower, as in the
  counterexample (`b`'s direct link to `d` is slower than the way through `a`
  and `c`), or lost.

Proposed fix (`leaf-no-answer`): keep and answer waiting requests only where
transport is enabled. With it `MC_Diamond.batched.fixed` passes. (The same
black hole also shows up with both ways to the leaf in gateway mode,
`MC_Diamond.gateway`, where transport nodes search for the path themselves.)

<details><summary>Counterexample (MC_Diamond.batched)</summary>

```
 1. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@m1, b@m2; clock = 2
 2. RecvAnn: a gets announce #1 em=1 hops=0 on m1; path[a]: via d 1h on m1 [#1@1]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 3. RequestPath: b sends PR#1 from b -> c@m4, d@m2; prPending = {'d': False, 'c': False, 'b': True, 'a': False}
 4. RecvPR: c gets PR#1 from b on m4
 5. RequestPath: b sends PR#2 from b -> c@m4, d@m2
 6. RecvPR: c gets PR#2 from b on m4
 7. Rebroadcast: a sends announce #1 em=1 hops=1 via a -> c@m3, d@m1; at[a]: rebroadcast #1 hops=1 tries=1 heard=0
 8. RecvAnn: c gets announce #1 em=1 hops=1 via a on m3; c sends announce #1 em=1 hops=2 via c (path response) -> b@m4; path[c]: via a 2h on m3 [#1@1]
 9. RecvAnn: b gets announce #1 em=1 hops=2 via c (path response) on m4; path[b]: via c 3h on m4 [#1@1]

final paths: d: -; c: via a 2h on m3 [#1@1]; b: via c 3h on m4 [#1@1]; a: via d 1h on m1 [#1@1]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F7` reproduces it, and
continues past the counterexample: `d`'s own announce then reaches `b` and is
rejected, and a data packet from `b` stops at `c`. `F7-control`, with one
request only, gives `b` its direct path, and the packet reaches `d`.

<details><summary>Real-code run (F7)</summary>

```
d announces: announce #1 em=1796659012 hops=0
a receives announce #1 em=1796659012 hops=0 from d on m1
b asks for a path to d
c receives path request from b from b on m4
b asks for a path to d
c receives path request from b from b on m4
c waits with requests from ['m4']
a jobs (+6 s): sends announce #1 em=1796659012 hops=1 via a on m1; sends announce #1 em=1796659012 hops=1 via a on m3
c receives announce #1 em=1796659012 hops=1 via a from a on m3
b receives announce #1 em=1796659012 hops=2 via c (path response) from c on m4
b receives announce #1 em=1796659012 hops=0 from d on m2
paths now: a: via d (1 hops); b: via c (3 hops); c: via a (2 hops)
c receives data for d via c hops=0 from b on m4
a packet for d from b goes b -> c
F7: REPRODUCED (14.1 s): b's path is via c, which does not forward: data goes b -> c and stops; d's own announce #1 was rejected as already seen
```
</details>

## F6. On a shared channel the responder's own next hop overhears a path response (Medium)

The "next hop is the requestor" check (:4040) keeps a node from answering the
node it routes through. On a LoRa channel the answer to `b` is heard by
everyone, including `c`'s own next hop `a`. Having lost its path (a restart
here; F3's unresponsive mark does the same), `a` takes `c`'s path response:
`a` through `c`, `c` through `a`.

The window is wide. `c` answers from its path table, so any path request for
`d` on the channel after `a` restarts and before `d` announces again will do.
And nothing asks `d`: on interfaces in `full` mode (the default) `a` does not
pass on a path request for a destination it does not know (:3992-3999;
recursive path requests are off by default). So the loop stays until `d`
announces again.

The `feasible-unresp` fix does not cover it (`MC_Lora.overheard.fixed` still
loops); a fix is still to be designed.

<details><summary>Counterexample (MC_Lora.overheard)</summary>

```
 1. RequestPath: b sends PR#1 from b -> a@L, c@L; prPending = {'d': False, 'c': False, 'a': False, 'b': True}
 2. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@p1; clock = 2
 3. RecvAnn: a gets announce #1 em=1 hops=0 on p1; path[a]: via d 1h on p1 [#1@1]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 4. Rebroadcast: a sends announce #1 em=1 hops=1 via a -> b@L, c@L, d@p1; at[a]: rebroadcast #1 hops=1 tries=1 heard=0
 5. RecvAnn: c gets announce #1 em=1 hops=1 via a on L; path[c]: via a 2h on L [#1@1]; at[c]: rebroadcast #1 hops=2 tries=0 heard=0
 6. RecvPR: c gets PR#1 from b on L; at[c]: PR-answer on L #1 hops=2 tries=1 heard=0; held[c]: rebroadcast #1 hops=2 tries=0 heard=0
 7. Restart: path[a]: -; at[a]: -
 8. Rebroadcast: c sends announce #1 em=1 hops=2 via c (path response) -> a@L, b@L; at[c]: rebroadcast #1 hops=2 tries=0 heard=0; held[c]: -
 9. RecvAnn: a gets announce #1 em=1 hops=2 via c (path response) on L; path[a]: via c 3h on L [#1@1]

final paths: d: -; c: via a 2h on L [#1@1]; a: via c 3h on L [#1@1]; b: -
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F6` reproduces it. `F6-control`, where `a` does not restart, has `a` keep its path through `d`: no loop.

<details><summary>Real-code run (F6)</summary>

```
b asks for a path to d
d announces: announce #1 em=1796655381 hops=0
a receives announce #1 em=1796655381 hops=0 from d on p1
a jobs (+1 s): sends announce #1 em=1796655381 hops=1 via a on L; sends announce #1 em=1796655381 hops=1 via a on p1
c receives announce #1 em=1796655381 hops=1 via a from a on L
c receives path request from b from b on L
c answers b from its table (held announce: yes)
a crashes and starts again (path table lost, identity kept)
c jobs (+1 s): sends announce #1 em=1796655381 hops=2 via c (path response) on L
a receives announce #1 em=1796655381 hops=2 via c (path response) from c on L
paths now: a: via c (3 hops); b: no path; c: via a (2 hops)
F6: REPRODUCED (14.6 s): loop a -> c -> a: a took c's path response to b
```
</details>

## F2. A path request answered while the announce waits: it stops at the requester (Medium)

`a` has accepted `d`'s announce and waits to pass it on. `b` asks for a path.
`a` holds the waiting announce, answers `b` with a path response, then sends
the held announce (:4074-4078, :1017-1023): the mechanism exists so that the
announce still propagates. It does go out, but `b` already has its random blob
from the path response and drops every copy as seen (:2629-2633). `b` never
passes it on; `c` does not hear of `d` until `d` announces again, or until `c`
asks itself. Nothing is lost on the way.

The window is the rebroadcast delay (0–0.5 s plus the job interval). On a
busy interface the real code also queues announces behind the announce cap
while path responses go out at once; the model does not have that queue, so
there the window is probably much longer.

<details><summary>Counterexample (MC_Line.held)</summary>

```
 1. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@m1; clock = 2
 2. RecvAnn: a gets announce #1 em=1 hops=0 on m1; path[a]: via d 1h on m1 [#1@1]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 3. RequestPath: b sends PR#1 from b -> a@m2, c@m3; prPending = {'d': False, 'c': False, 'a': False, 'b': True}
 4. RecvPR: a gets PR#1 from b on m2; at[a]: PR-answer on m2 #1 hops=1 tries=1 heard=0; held[a]: rebroadcast #1 hops=1 tries=0 heard=0
 5. RecvPR: c gets PR#1 from b on m3
 6. Rebroadcast: a sends announce #1 em=1 hops=1 via a (path response) -> b@m2; at[a]: rebroadcast #1 hops=1 tries=0 heard=0; held[a]: -
 7. RecvAnn: b gets announce #1 em=1 hops=1 via a (path response) on m2; path[b]: via a 2h on m2 [#1@1]
 8. Rebroadcast: a sends announce #1 em=1 hops=1 via a -> b@m2, d@m1; at[a]: rebroadcast #1 hops=1 tries=1 heard=0
 9. RecvAnn: b gets announce #1 em=1 hops=1 via a on m2
10. RecvAnn: d gets announce #1 em=1 hops=1 via a on m1
11. Rebroadcast: a sends announce #1 em=1 hops=1 via a -> b@m2, d@m1; at[a]: rebroadcast #1 hops=1 tries=2 heard=0
12. RecvAnn: d gets announce #1 em=1 hops=1 via a on m1
13. RecvAnn: b gets announce #1 em=1 hops=1 via a on m2
14. Complete: at[a]: -

final paths: d: -; c: -; a: via d 1h on m1 [#1@1]; b: via a 2h on m2 [#1@1]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F2` reproduces it. `F2-control`, where nobody asks for a path, has `b` pass the announce on to `c`.

<details><summary>Real-code run (F2)</summary>

```
d announces: announce #1 em=1796655285 hops=0
a receives announce #1 em=1796655285 hops=0 from d on m1
a waits to pass it on: announce table hops=1 retries=0
b asks for a path to d
a receives path request from b from b on m2
a answers with a path response and holds the announce: held=yes
c receives path request from b from b on m3
a jobs (+1 s): sends announce #1 em=1796655285 hops=1 via a (path response) on m2
b receives announce #1 em=1796655285 hops=1 via a (path response) from a on m2
a jobs (+1 s): sends announce #1 em=1796655285 hops=1 via a on m1; sends announce #1 em=1796655285 hops=1 via a on m2
b receives announce #1 em=1796655285 hops=1 via a from a on m2
d receives announce #1 em=1796655285 hops=1 via a from a on m1
a jobs (+6 s): sends announce #1 em=1796655285 hops=1 via a on m1; sends announce #1 em=1796655285 hops=1 via a on m2
b receives announce #1 em=1796655285 hops=1 via a from a on m2
d receives announce #1 em=1796655285 hops=1 via a from a on m1
b jobs (+1 s): sends nothing
b jobs (+6 s): sends nothing
paths now: a: via d (1 hops); b: via a (2 hops); c: no path
F2: REPRODUCED (2.6 s): b got the announce (path response, then the held broadcast) but never passed it on; c has a path: False
```
</details>

## F8. An announce held by ingress control is dropped after a path response: it stops there (Medium)

During an announce burst on an interface (more than 10 announces a second,
or 3 on an interface that has been up less than 2 hours), a transport node
holds the announces for destinations it does not know yet (:2155-2166), and
releases them one at a time once the burst is over (`Interface.py:308-345`).
If the node itself asks for a path to one of those destinations meanwhile,
the destination answers with a path response. The path response is not held
(the destination now has a waiting request, :2158) and, like every path
response, not passed on. It is newer than the held announce, so when the
hold ends the held announce can no longer improve the path and is dropped
(`Interface.py:325-327`). The broadcast stops at this node: nodes further on
do not hear of the destination until it announces again, or until they ask
themselves. Nothing is lost on the way.

The window is the whole hold: at least the 15 s burst penalty, longer while
the burst lasts. As in F2, the node ends up with a path response and drops
the broadcast; but here the path response carries a newer emission time, so
F2's fix (`pass-on-after-pr`) does not cover it. No fix proposed yet.

<details><summary>Counterexample (MC_Line.ingress)</summary>

```
 1. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@m1; clock = 2
 2. RecvAnn: a gets announce #1 em=1 hops=0 on m1; a on m1, held by ingress control: announce #1 em=1 hops=0
 3. RequestPath: a sends PR#1 from a -> b@m2, d@m1; prPending = {'d': False, 'c': False, 'b': False, 'a': True}
 4. RecvPR: d gets PR#1 from a on m1; d sends announce #2 em=2 hops=0 (path response) -> a@m1; clock = 3
 5. RecvAnn: a gets announce #2 em=2 hops=0 (path response) on m1; path[a]: via d 1h on m1 [#2@2]
 6. RecvPR: b gets PR#1 from a on m2
 7. IngressRelease: a on m1, held by ingress control: -

final paths: d: -; c: -; b: -; a: via d 1h on m1 [#2@2]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F8` reproduces it. The
harness puts `a`'s interface to `d` into a burst, as if announces for other
new destinations had just come in (`burst` in `harness/node.py`); there is
one destination in the harness, so it cannot cause the burst itself.
`F8-control`, without `a`'s path request, releases the held announce after
the penalty and passes it on to `b` and `c`.

<details><summary>Real-code run (F8)</summary>

```
a's interface to d is in an ingress burst (announces for new destinations are held)
d announces: announce #1 em=1796666112 hops=0
a receives announce #1 em=1796666112 hops=0 from d on m1
a holds the announce: held=1, a has a path: False
a asks for a path to d
d receives path request from a from a on m1
a receives announce #2 em=1796666164 hops=0 (path response) from d on m1
a took the path response: a has a path: True
b receives path request from a from a on m2
a jobs (+10 s): sends nothing
b jobs (+6 s): sends nothing
(five more rounds of a's and b's jobs, 60 s in all: nothing sent)
paths now: a: via d (1 hops); b: no path; c: no path
F8: REPRODUCED (53.1 s): a dropped the held announce (held now 0) because its path response is newer; b has a path: False, c has a path: False
```
</details>

## F1. A path response and an announce in the same second: the announce stops (Low)

`a` asks for a path; `d` answers, then announces in the same second. `a` takes
the path response (path responses are not passed on, :2722). The broadcast
has the same emission time, so it is not "more recently emitted"
(:2629-2633), and is dropped. `a` never passes it on.

**F1 and F2 have one root:** an announce learned from a path response is
never passed on, and a later broadcast copy of it (F2), or a broadcast from
the same second (F1), is dropped as nothing new. Proposed fix
(`pass-on-after-pr`): when a broadcast copy arrives for an announce that this
node has only from a path response, let it through the early prefilter
(:2131-2144) and treat it as new, so it is passed on. The model showed that
changing only the decision at :2629 is not enough: once the node's own path
request has timed out, the prefilter drops the copy first.

<details><summary>Counterexample (MC_Line.same-second)</summary>

```
 1. Tick: clock = 2
 2. RequestPath: a sends PR#1 from a -> b@m2, d@m1; prPending = {'d': False, 'c': False, 'a': True, 'b': False}
 3. RecvPR: b gets PR#1 from a on m2
 4. RecvPR: d gets PR#1 from a on m1; d sends announce #1 em=2 hops=0 (path response) -> a@m1
 5. DestAnnounce: d sends announce #2 em=2 hops=0 -> a@m1
 6. RecvAnn: a gets announce #1 em=2 hops=0 (path response) on m1; path[a]: via d 1h on m1 [#1@2]
 7. RecvAnn: a gets announce #2 em=2 hops=0 on m1

final paths: d: -; c: -; a: via d 1h on m1 [#1@2]; b: -
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F1` reproduces it. `F1-control`, where `d` announces one second later, has `a` pass the announce on to `b`.

<details><summary>Real-code run (F1)</summary>

```
d announces: announce #1 em=1796655272 hops=0
LOST: announce #1 em=1796655272 hops=0 d->a on m1
(the warm-up announce #1 is lost, so nobody knows d yet)
a asks for a path to d
d receives path request from a from a on m1
d announces: announce #2 em=1796655283 hops=0
path response emitted at 1796655283, announce at 1796655283: same second
a receives announce #3 em=1796655283 hops=0 (path response) from d on m1
a receives announce #2 em=1796655283 hops=0 from d on m1
a jobs (+1 s): sends nothing
a jobs (+6 s): sends nothing
b receives path request from a from a on m2
paths now: a: via d (1 hops); b: no path; c: no path
F1: REPRODUCED (11.1 s): a has a path from the path response, dropped the same-second announce and passed nothing on; b has a path: False
```
</details>

## F4. An older announce cancels the retry of a newer one (Low)

`a` waits to retry `d`'s newer announce. It hears `b` pass on `d`'s *older*
announce at one hop more and takes that as "passed on", cancelling the retry:
:2566-2590 compare hop counts only, not which announce it is. The retry is
the only protection against a lost first transmission, so with one lost
packet `b` and `c` keep the older announce. Proposed fix (`same-announce`):
also require the same random blob as the waiting entry.

<details><summary>Counterexample (MC_Line.foreign-cancel)</summary>

```
 1. Tick: clock = 2
 2. DestAnnounce: d sends announce #1 em=2 hops=0 -> a@m1; clock = 3
 3. DestAnnounce: d sends announce #2 em=3 hops=0 -> a@m1; clock = 4
 4. RecvAnn: a gets announce #1 em=2 hops=0 on m1; path[a]: via d 1h on m1 [#1@2]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 5. Rebroadcast: a sends announce #1 em=2 hops=1 via a -> b@m2, d@m1; at[a]: rebroadcast #1 hops=1 tries=1 heard=0
 6. RecvAnn: a gets announce #2 em=3 hops=0 on m1; path[a]: via d 1h on m1 [#1@2,#2@3]; at[a]: rebroadcast #2 hops=1 tries=0 heard=0
 7. RecvAnn: b gets announce #1 em=2 hops=1 via a on m2; path[b]: via a 2h on m2 [#1@2]; at[b]: rebroadcast #1 hops=2 tries=0 heard=0
 8. Rebroadcast: a sends announce #2 em=3 hops=1 via a -> b@m2, d@m1; at[a]: rebroadcast #2 hops=1 tries=1 heard=0
 9. Rebroadcast: b sends announce #1 em=2 hops=2 via b -> a@m2, c@m3; at[b]: rebroadcast #1 hops=2 tries=1 heard=0
10. RecvAnn: a gets announce #1 em=2 hops=2 via b on m2; at[a]: -; foreignCancel = True

final paths: d: -; c: -; a: via d 1h on m1 [#1@2,#2@3]; b: via a 2h on m2 [#1@2]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F4` reproduces it. `F4-control`, where the older announce from `b` does not reach `a`, has `a` retry the newer one, and `b` gets it.

<details><summary>Real-code run (F4)</summary>

```
d announces: announce #1 em=1796655326 hops=0
a receives announce #1 em=1796655326 hops=0 from d on m1
a jobs (+1 s): sends announce #1 em=1796655326 hops=1 via a on m1; sends announce #1 em=1796655326 hops=1 via a on m2
d announces: announce #2 em=1796655333 hops=0
a receives announce #2 em=1796655333 hops=0 from d on m1
b receives announce #1 em=1796655326 hops=1 via a from a on m2
a jobs (+1 s): sends announce #2 em=1796655333 hops=1 via a on m1; sends announce #2 em=1796655333 hops=1 via a on m2
b jobs (+1 s): sends announce #1 em=1796655326 hops=2 via b on m2; sends announce #1 em=1796655326 hops=2 via b on m3
a receives announce #1 em=1796655326 hops=2 via b from b on m2
a's pending retry of the newer announce: GONE
LOST: announce #2 em=1796655333 hops=1 via a a->b on m2
a jobs (+6 s): sends nothing
b has the newer announce: False
F4: REPRODUCED (6.5 s): the older announce ended a's retry of the newer one; with its first copy lost, b keeps the older one
```
</details>

## F9. A second path request overwrites the held announce: it is never passed on (Low)

`a` has accepted `d`'s announce and waits to pass it on (0 to 0.5 s). A path
request from `c` arrives: as in F2, `a` moves the waiting announce aside
(`held_announces`) and answers `c` after a 0.4 s grace (:4044-4085). A
second request with another tag arrives within that grace: `a` again moves
whatever waits in the announce table aside, which is now its first answer,
overwriting the held broadcast (:4080-4082). After the answers go out, the
first answer is put back and sent a second time (:1017-1023); the broadcast
is gone. `a` never passes the announce on: `b` does not hear of `d` until
`d` announces again, or until `b` asks itself. Nothing is lost on the way.

It needs two path requests within 0.4 s, from one node or two, while the
node they reach waits to pass the announce on. The effect is F2's, but here
the announce is never sent at all, so F2's fix does not help:
`MC_Ring.requests.fixed` fails the same way. A fix would keep a held
broadcast that is already there. No fix in the model yet.

<details><summary>Counterexample (MC_Ring.requests)</summary>

```
 1. RequestPath: c sends PR#1 from c -> a@ca, b@bc; prPending = {'d': False, 'c': True, 'b': False, 'a': False}
 2. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@p1; clock = 2
 3. RecvAnn: a gets announce #1 em=1 hops=0 on p1; path[a]: via d 1h on p1 [#1@1]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 4. RecvPR: b gets PR#1 from c on bc
 5. RequestPath: c sends PR#2 from c -> a@ca, b@bc
 6. RecvPR: b gets PR#2 from c on bc
 7. RecvPR: a gets PR#1 from c on ca; at[a]: PR-answer on ca #1 hops=1 tries=1 heard=0; held[a]: rebroadcast #1 hops=1 tries=0 heard=0
 8. RecvPR: a gets PR#2 from c on ca; held[a]: PR-answer on ca #1 hops=1 tries=1 heard=0
 9. Rebroadcast: a sends announce #1 em=1 hops=1 via a (path response) -> c@ca; held[a]: -
10. RecvAnn: c gets announce #1 em=1 hops=1 via a (path response) on ca; path[c]: via a 2h on ca [#1@1]
11. Rebroadcast: a sends announce #1 em=1 hops=1 via a (path response) -> c@ca; at[a]: PR-answer on ca #1 hops=1 tries=2 heard=0
12. RecvAnn: c gets announce #1 em=1 hops=1 via a (path response) on ca
13. Complete: at[a]: -

final paths: d: -; c: via a 2h on ca [#1@1]; b: -; a: via d 1h on p1 [#1@1]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F9` reproduces it on the
ring (`d --p1-- a`, and `a`, `b`, `c` in a triangle). `F9-control`, with one
request, puts the broadcast back after the answer, and `b` hears it.

<details><summary>Real-code run (F9)</summary>

```
d announces: announce #1 em=1796689101 hops=0
a receives announce #1 em=1796689101 hops=0 from d on p1
a waits to pass it on: announce table hops=1 retries=0
c asks for a path to d
c asks for a path to d
a receives path request from c from c on ca
a receives path request from c from c on ca
a answers c and holds an entry: held=the first answer
b receives path request from c from c on bc
b receives path request from c from c on bc
a jobs (+1 s): sends announce #1 em=1796689101 hops=1 via a (path response) on ca
c receives announce #1 em=1796689101 hops=1 via a (path response) from a on ca
a jobs (+1 s): sends announce #1 em=1796689101 hops=1 via a (path response) on ca
c receives announce #1 em=1796689101 hops=1 via a (path response) from a on ca
paths now: a: via d (1 hops); b: no path; c: via a (2 hops)
F9: REPRODUCED (17.8 s): a answered c twice and never passed the announce on; b has a path: False

```
</details>

## F5. After a crash a node takes back its own announce: loop (Design)

`a` crashes after passing `d`'s announce to `b`, then hears `b`'s copy and,
with an empty table, accepts it. Reticulum has no route withdrawal; the next
announce repairs this. A clean shutdown saves the tables, a crash or power
loss does not.

The same happens when a path is dropped by hand (`rnpath -d`,
`drop_all_via`): `expire_path` marks it expired and the next cull, within
seconds, removes it, so a copy of the announce still on its way back is
accepted. The model finds this whenever a check allows an expiry and checks
`NoLoop` (`MC_Ring.repair-expire` checks only that the next announce repairs
it). Paths that time out do so after days, long after the copies are gone.

<details><summary>Counterexample (MC_Line.restart)</summary>

```
 1. DestAnnounce: d sends announce #1 em=1 hops=0 -> a@m1; clock = 2
 2. RecvAnn: a gets announce #1 em=1 hops=0 on m1; path[a]: via d 1h on m1 [#1@1]; at[a]: rebroadcast #1 hops=1 tries=0 heard=0
 3. Rebroadcast: a sends announce #1 em=1 hops=1 via a -> b@m2, d@m1; at[a]: rebroadcast #1 hops=1 tries=1 heard=0
 4. RecvAnn: b gets announce #1 em=1 hops=1 via a on m2; path[b]: via a 2h on m2 [#1@1]; at[b]: rebroadcast #1 hops=2 tries=0 heard=0
 5. Restart: path[a]: -; at[a]: -
 6. Rebroadcast: b sends announce #1 em=1 hops=2 via b -> a@m2, c@m3; at[b]: rebroadcast #1 hops=2 tries=1 heard=0
 7. RecvAnn: a gets announce #1 em=1 hops=2 via b on m2; path[a]: via b 3h on m2 [#1@1]; at[a]: rebroadcast #1 hops=3 tries=0 heard=0

final paths: d: -; c: -; a: via b 3h on m2 [#1@1]; b: via a 2h on m2 [#1@1]
```
</details>

**Real code:** `.venv/bin/python -m harness.repro F5` reproduces it.

<details><summary>Real-code run (F5)</summary>

```
d announces: announce #1 em=1796655369 hops=0
a receives announce #1 em=1796655369 hops=0 from d on m1
a jobs (+1 s): sends announce #1 em=1796655369 hops=1 via a on m1; sends announce #1 em=1796655369 hops=1 via a on m2
b receives announce #1 em=1796655369 hops=1 via a from a on m2
a crashes and starts again (path table lost, identity kept)
b jobs (+1 s): sends announce #1 em=1796655369 hops=2 via b on m2; sends announce #1 em=1796655369 hops=2 via b on m3
a receives announce #1 em=1796655369 hops=2 via b from b on m2
paths now: a: via b (3 hops); b: via a (2 hops); c: no path
a receives data for d via a hops=0 from b on m2
b receives data for d via b hops=1 from a on m2
a receives data for d via a hops=2 from b on m2
a packet for d from b goes b -> a -> b -> a and is dropped
F5: REPRODUCED (11.7 s): loop a -> b -> a; probe went b -> a -> b -> a
```
</details>

---

## Still to do

- A fix for F6, F8 and F9.
- F3 and F2 with the announce cap holding announces back: the harness runs
  its interfaces fast, so the cap never queues anything; on slow interfaces
  both windows are probably much longer.
- The destination's clock going back (devices without a real-time clock,
  NTP steps): its new announces are older than what the network holds.
- Restoring a saved path table on its own: `MC_Ring.restore` finds F5 (a
  crash before anything was saved) first.
- The 14 checks that ran out of time (see [COVERAGE.md](COVERAGE.md)): more
  time, or smaller networks that keep the same mechanism.
