# Findings

Model: `specs/Routing.tla`. Reference: Reticulum (RNS) 1.6.1, commit `f55c0c6`.
Line numbers are `RNS/Transport.py` at that commit.

**Status:** every finding below is reproduced in the model (`scripts/check.sh
specs/<check>.cfg` prints the same trace) and was checked by reading the
source. **None has been reproduced on running reference instances yet**; a
replay harness for that is being built. Severity is provisional until then.

## Summary

| ID | Severity | What happens | Needs | Lasts until | Model check | Proposed fix in the model |
|---|---|---|---|---|---|---|
| F3 | High | Two nodes route a destination to each other | A link request through a node next to the destination times out; a later copy of the same announce from downstream | the destination announces again, or the paths expire | `MC_Line.unresponsive` | `feasible-unresp`: passes |
| F6 | Medium | A path response on a shared channel closes a loop through the responder | A node on the channel without a path (crash, expiry, or F3's mark) | as F3 | `MC_Lora.overheard` | none yet (still loops with all fixes) |
| F2 | Medium | An announce stops at a node that asked for a path at the wrong moment | A path request reaching a neighbour while that neighbour waits to pass the announce on | the destination announces again, or nodes behind ask themselves | `MC_Line.held` | `pass-on-after-pr`: passes |
| F1 | Low | An announce stops at the first node | The destination answers a path request and announces in the same second | as F2 | `MC_Line.same-second` | `pass-on-after-pr`: passes |
| F4 | Low | An older announce cancels the retry of a newer one | Two announces of a destination in flight, and a lost packet | the destination announces again | `MC_Line.foreign-cancel` | `same-announce`: passes |
| F5 | Design | A crashed node takes back its own announce: loop | A crash or power loss | as F3 | `MC_Line.restart` | n/a |

Severity:

- **High**: normal operation, no fault or lost packet needed, and traffic to
  the destination is lost for as long as it lasts.
- **Medium**: needs a timing window or a common fault, with the same kind of
  effect; or makes another finding much easier to hit.
- **Low**: needs a fault and a coincidence together, or only weakens the
  recovery from lost packets.
- **Design**: how Reticulum is meant to work (no route withdrawal), listed so
  the others can be told apart from it.

Topologies:

- *Line* (`MC_Line.tla`): `d --m1-- a --m2-- b --m3-- c`, point-to-point links;
  `a` and `b` are transport nodes, `c` is a leaf, `d` hosts the destination.
- *LoRa* (`MC_Lora.tla`): `d --p1-- a`, and `a`, `b`, `c` (all transport nodes)
  on one shared channel.

Sanity checks: `MC_Line.baseline` (nothing lost, expired or restarted, no
path requests) passes: no loops, and every node learns the newest announce.
`MC_Lora.lossy` (one loss, one path request, no restarts or expiry) is meant
to show no loop on the shared channel.

Reading a trace: `#2 em=3` is the destination's second announce, emitted at
second 3; `via a` is the transport id in the header; `path[a]` is `a`'s path
table entry (next hop, hops, medium, the random blobs it holds); `at[a]` is
its announce table entry (`tries` = retries, `heard` = local rebroadcasts
heard).

---

## F3. A path marked unresponsive takes back its own announce: loop (High)

`a` is one hop from `d`. A link request through `a` is never proved, so `a`
marks its path unresponsive (:1140-1162). Then `a` hears `b`'s copy of the same
announce, which `b` got from `a`. For the same emission time, an unresponsive
path takes the announce from any neighbour at any hop count (:2675-2681). `a`
now routes to `d` through `b`, and `b` through `a`. Packets for `d` go round
once and are dropped by the duplicate filter. No crash, expiry or lost packet
is needed.

On a point-to-point link `b`'s own rebroadcast usually arrives before the link
request times out, so the late copy has to come from somewhere else: a retry
held back by the announce cap, or a path response from another node after
`a` asks again (`a` sends a path request right after the mark). F6 shows the
latter on a shared channel.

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

## F6. On a shared channel the responder's own next hop overhears a path response (Medium)

The "next hop is the requestor" check (:4040) keeps a node from answering the
node it routes through. On a LoRa channel the answer to `b` is heard by
everyone, including `c`'s own next hop `a`. Having lost its path (a restart
here; F3's unresponsive mark does the same), `a` takes `c`'s path response:
`a` through `c`, `c` through `a`. The `feasible-unresp` fix does not cover it
(`MC_Lora.overheard.fixed` still loops); a fix is still to be designed.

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

## F5. After a crash a node takes back its own announce: loop (Design)

`a` crashes after passing `d`'s announce to `b`, then hears `b`'s copy and,
with an empty table, accepts it. Reticulum has no route withdrawal; the next
announce repairs this. A clean shutdown saves the tables, a crash or power
loss does not.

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

---

## Still to do

- Reproduce F1–F6 on running reference instances (replay harness).
- A fix for F6.
- The destination's clock going back (devices without a real-time clock,
  NTP steps): its new announces are older than what the network holds.
