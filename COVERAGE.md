# How far the model can be trusted

A model check is only as good as the model. This file collects the evidence
from four angles:

1. **Does the model do what the code does?** Random runs of the real code,
   each checked step by step against the model ([conformance](#conformance)).
2. **What did those runs go through?** Which parts of the model and which
   lines of the code ([coverage](#coverage)).
3. **What do the checks show, and within which bounds?**
   ([model checks](#model-checks)).
4. **Would the properties notice a bug?** Deliberate bugs in the model
   ([mutation tests](#mutation-tests)).

Everything here is re-run with the commands in the [README](README.md).
The reference is RNS 1.6.1, commit `f55c0c6`.

## Conformance

`harness/fuzz.py` runs four reference instances with random steps, and logs
each step with every instance's tables after it. `specs/Trace.tla` then has
TLC find a run of the model that takes the same steps and ends each step in
the same state: path table (next hop, hops, random blobs, which announce,
interface, unresponsive and expired flags), announce table entry, held
announce, path request tags, in-flight and waiting requests, rate-limit
state, the announce cap's queue, and every packet in flight.

| Network (`harness/fuzz.py`) | What is different | Runs | Accepted |
|---|---|---|---|
| `line` | as `MC_Line` | 18 | 18 |
| `lora` | as `MC_Lora` | 12 | 12 |
| `ring` | as `MC_Ring` | 18 | 18 |
| `diamond` | as `MC_Diamond` | 18 | 18 |
| `lora-gateway` | a's LoRa interface in gateway mode | 18 | 18 |
| `lora-ap` | a's LoRa interface in access-point mode | 12 | 12 |
| `lora-roaming` | c's LoRa interface in roaming mode | 12 | 12 |
| `lora-boundary` | a's link to d in boundary mode | 12 | 12 |
| `lora-capped` | LoRa channel slow (announce cap queues), a's interface gateway | 18 | 18 |
| `diamond-gateway` | both ways to the leaf in gateway mode | 12 | 12 |
| `line-boundary` | b: boundary towards a, gateway towards c | 6 | 6 |
| `lora-mixed` | boundary, roaming and boundary interfaces on one channel | 6 | 6 |
| `ring-modes` | a mode on each of four interfaces, one slow link | 6 | 6 |
| **all** | | **168** | **168** |

Runs have 40 or 70 random steps each. The rate limit is on at every
transport node (one announce per hour, with a grace of 0 or 1 by seed), so
runs see announces blocked and let through.

In all, 9,960 steps: 4,112 timer runs, 3,191 deliveries,
592 announces by the destination, 516 seconds on the destination's clock,
336 path requests by applications, 329 failed links, 289 saves of the path
table, 235 losses, 167 crashes, 142 path expiries, 41 hour-long waits and 10
releases of the announce cap's queue.

### Gaps found on the way

Each of these was a run of the real code the model could not follow (the
last came from replaying F3). All were gaps in the model or the harness,
not bugs in the code, and each is fixed.

- **Failed link, the order of sends.** On a failed link the code runs the
  announce table first, so a pending rebroadcast goes out before the
  rediscovery request. The trace spec now lets the announce job run on
  either side of the link failure.
- **Rediscovery with nowhere to send.** With a path on its only interface,
  the rediscovery request goes nowhere. The model still used up a request
  tag; now it only does when the request is sent.
- **Restore needs the announce cache.** A saved path table refers to
  announces in a cache that is written every 15 s; a restore without the
  cached announce drops the path. The harness's save now writes the caches
  first, as a clean shutdown does.
- **One request per interface.** A node that asks for a path sends one
  request on each interface; the harness waited for the first only.
- **The rediscovery request itself.** The first model marked a path
  unresponsive without the request the code sends with the mark. That
  request heals F3 whenever the destination answers (F3 went from High to
  Medium).

## Coverage

### The model

`scripts/trace-coverage.py` adds up TLC's coverage report over the 168
trace checks: an expression counts as reached when TLC evaluated it in a
state the real code was in. Of the 901 expressions in the parts of the model
the trace checks use, 897 were reached. The 4 that never were are the
ingress hold in `HandleAnn`: the random runs keep ingress control off (F8's
replay turns it on, but is not a trace check).

Parts of the model no random run can reach, because the harness has no step
for them, so they are checked by TLC only:

- `ClockBack`: the destination's clock going back;
- `IngressRelease`: releasing an announce held by ingress control;
- `Rebalance`: a link proof rewriting a path's hop count;
- `CapStale`: a stale announce leaving the cap queue;
- the inbound queue's priority (`AnnIndex` with `"priority"`): the harness
  handles every packet as it arrives.

TLC's measure is coarse: a reached expression is a part of the model the
code was in when TLC tried it, not proof that every outcome of it was seen.
The state comparison after every step is what pins the model to the code.

### The code

`scripts/code-coverage.py` counts, for each part of the reference the model
describes, how many of its lines ran in the conformance runs:

| Lines that ran | Part of the reference |
|---|---|
| 36 of 48 | `Transport.py:556-620` restore the saved path table at start |
| 36 of 40 | `Transport.py:965-1030` announce table job: rebroadcast, retries, held announces |
| 36 of 43 | `Transport.py:1094-1176` failed links: unresponsive mark, rediscovery request |
| 44 of 59 | `Transport.py:1196-1270` culling: paths, path requests, in-flight and waiting requests |
| 55 of 84 | `Transport.py:1761-1880` outbound announces: interface modes, announce cap and queue |
| 27 of 37 | `Transport.py:2117-2170` inbound announce: prefilter, ingress control |
| 52 of 62 | `Transport.py:2170-2260` inbound path request: tags, in-flight batching |
| 149 of 223 | `Transport.py:2560-2938` announce processing: heard rebroadcasts, path table, rate limit, answers |
| 20 of 31 | `Transport.py:3822-3860` expire_path, path states |
| 26 of 33 | `Transport.py:3905-3962` request_path |
| 85 of 117 | `Transport.py:3986-4185` path_request: local answer, table answer, recursive search |
| 20 of 20 | `Transport.py:4274-4296` sending rediscovery requests |
| 14 of 15 | `Transport.py:4463-4480` announce_prefilter |
| 37 of 46 | `Transport.py:4527-4600` save_path_table |
| 25 of 31 | `Interfaces/Interface.py:456-495` process_announce_queue |
| 30 of 32 | `Storage.py:69-110` AnnounceRateTable.check_and_update |
| **692 of 921 (75%)** | |

The lines that never ran fall in three groups:

- **Not in the model** (most of the rest): local clients and shared
  instances, tunnels, announce handlers (application callbacks), gravity,
  allowed destination types, path request stamps, egress and ingress
  limiting, culling by pool size or hop limit, a leaf's own failed link,
  logging and error handling.
- **In the model, never run on the code** (the model's version of these is
  checked by TLC, but not against the code):
  - an expired path replaced by an announce with a new random blob
    (`Transport.py:2666-2667`);
  - an announce not broadcast because its next hop is on a boundary
    interface (`:1788-1790`);
  - a newer announce replacing one already in the cap queue (`:1839-1852`),
    and stale entries leaving the queue (`Interface.py:468-472`);
  - a recursive path request held back by queued announces or the cap
    (`:3947-3953`);
  - a search for a destination that already has a discovery entry
    (`:4100-4101`, `:4138`);
  - a rate-limit violation count going down (`Storage.py:97-98`).
- **Never needed:** waiting for a previous save, yielding during a long
  save.

## Model checks

`scripts/check.sh` runs every check in `specs/` and compares the result with
the check's `EXPECT:` line. Each check is a network, a budget of faults and
a set of invariants; TLC explores every ordering of events within the
budget.

With distinct seconds and no clock going back, the destination's clock
only orders its emissions (each one moves it on), and the model only
compares emission times. So every check runs with a clock bound of 1
(`one_second` in `scripts/gen-checks.py`), except the checks whose
counterexamples are printed in FINDINGS.md, which keep the settings the
traces were taken with.

Results of the last full run, at most 25 minutes per check on 5 to 7
cores:

- **54 checks**: 25 pass in full, 15 find the violation they expect, and
  14 are bounded. The 15: each finding (F1 to F9); F3 again on the boundary
  network; F2 again in `Line.repair`, where the request comes from a failed
  link's rediscovery; F5 in `Ring.restore`; and F6 and F9 with the fixes on,
  since neither has a fix yet.
- **Bounded** means a check meant to pass ran out of time without a
  violation: TLC got through the states in the States column (states
  generated, counting repeats), not all of them. These are the LoRa checks
  with gateway or boundary interfaces, a loss or inbound priority, and the
  Ring checks with a loss or another fault, 120 to 320 million states each.
- Beyond F1 to F9 the checks showed two things, both now in FINDINGS.md:
  F3 also happens on the boundary network (`Lora.boundary`), and a path
  dropped by hand loops like F5 (it was first found by a rate-limit check
  that allowed an expiry; that check no longer does).
- `Ring.restore` stops at F5, a crash before anything was saved: it does
  not show whether restoring a saved table can loop on its own.

| Check | What | Expected | Result | States | Time |
|---|---|---|---|---|---|
| `Diamond.baseline` | two equal ways to the leaf: no loops, every node learns the newest announce. | pass | passes | 97,252 | 4 s |
| `Diamond.baseline.fixed` | two equal ways to the leaf: no loops, every node learns the newest announce. With all proposed fixes. | pass | passes | 97,252 | 1 s |
| `Diamond.batched` | F7: path requests batched at a leaf: the leaf answers them itself. | `NextHopForwards` | `NextHopForwards` violated | 76,732 | 2 s |
| `Diamond.batched.fixed` | F7: path requests batched at a leaf: the leaf answers them itself. With all proposed fixes. | pass | passes | 30.0M | 145 s |
| `Diamond.gateway` | F7: both ways to the leaf in gateway mode. | `NextHopForwards` | `NextHopForwards` violated | 112,583 | 3 s |
| `Diamond.gateway.fixed` | F7: both ways to the leaf in gateway mode. With all proposed fixes. | pass | passes | 125.3M | 648 s |
| `Line.baseline` | nothing lost or expired, no path requests, distinct seconds: no loops, and every node learns the newest announce. | pass | passes | 1.5M | 15 s |
| `Line.baseline.fixed` | nothing lost or expired, no path requests, distinct seconds: no loops, and every node learns the newest announce. With all proposed fixes. | pass | passes | 994,171 | 10 s |
| `Line.foreign-cancel` | F4: an older announce cancels the retry of a newer one. | `NoForeignCancel` | `NoForeignCancel` violated | 5,097 | 1 s |
| `Line.foreign-cancel.fixed` | F4: an older announce cancels the retry of a newer one. With all proposed fixes. | pass | passes | 393,780 | 4 s |
| `Line.held` | F2: a path request answered while the announce waits to be passed on. | `ConvergedWhenQuiet` | `ConvergedWhenQuiet` violated | 2.3M | 12 s |
| `Line.held.fixed` | F2: a path request answered while the announce waits to be passed on. With all proposed fixes. | pass | passes | 39.1M | 158 s |
| `Line.ingress` | F8: a held announce is dropped once a path response arrives. | `ConvergedWhenQuiet` | `ConvergedWhenQuiet` violated | 15,440 | 1 s |
| `Line.ratelimit` | the announce rate limit blocks the destination for a while. | pass | passes | 2.3M | 20 s |
| `Line.ratelimit.fixed` | the announce rate limit blocks the destination for a while. With all proposed fixes. | pass | passes | 1.6M | 14 s |
| `Line.repair` | one fault of each kind, then the next announce (F2, the request being a failed link's rediscovery). | `RepairedByNextAnnounce` | `RepairedByNextAnnounce` violated | 24.6M | 74 s |
| `Line.restart` | F5 (by design): a restarted node takes back its own announce from downstream. | `NoLoop` | `NoLoop` violated | 3,472 | 1 s |
| `Line.same-second` | F1: a path response and a broadcast in the same second. | `ConvergedWhenQuiet` | `ConvergedWhenQuiet` violated | 6,952 | 1 s |
| `Line.same-second.fixed` | F1: a path response and a broadcast in the same second. With all proposed fixes. | pass | passes | 15.0M | 61 s |
| `Line.unresponsive` | F3: a path marked unresponsive takes back its own announce from downstream. | `NoLoop` | `NoLoop` violated | 10,805 | 2 s |
| `Line.unresponsive.fixed` | F3: a path marked unresponsive takes back its own announce from downstream. With all proposed fixes. | pass | passes | 5.0M | 28 s |
| `Lora.ap` | a's LoRa interface in access-point mode: no broadcast announces on it. | pass | passes | 15.3M | 84 s |
| `Lora.ap.fixed` | a's LoRa interface in access-point mode: no broadcast announces on it. With all proposed fixes. | pass | passes | 15.3M | 86 s |
| `Lora.boundary` | a's link to d in boundary mode (F3 when the failed link came in on L). | `NoLoop` | `NoLoop` violated | 42,414 | 2 s |
| `Lora.boundary.fixed` | a's link to d in boundary mode (F3 when the failed link came in on L). With all proposed fixes. | pass | no violation (bounded) | 122.6M | 1800 s |
| `Lora.capqueue` | the announce cap queues rebroadcasts on the LoRa channel. | pass | passes | 235.7M | 1371 s |
| `Lora.capqueue-gateway` | the announce cap on a gateway interface that searches. | pass | no violation (bounded) | 200.8M | 1500 s |
| `Lora.capqueue-gateway.fixed` | the announce cap on a gateway interface that searches. With all proposed fixes. | pass | no violation (bounded) | 196.4M | 1500 s |
| `Lora.capqueue.fixed` | the announce cap queues rebroadcasts on the LoRa channel. With all proposed fixes. | pass | passes | 102.5M | 588 s |
| `Lora.gateway` | a's LoRa interface in gateway mode: it searches for paths it lacks. | pass | passes | 134.6M | 1024 s |
| `Lora.gateway.fixed` | a's LoRa interface in gateway mode: it searches for paths it lacks. With all proposed fixes. | pass | passes | 155.2M | 1294 s |
| `Lora.lossy` | loops on the shared channel with nothing restarted, expired or marked: one loss, one path request. | pass | no violation (bounded) | 259.8M | 1501 s |
| `Lora.overheard` | F6: on a shared channel the responder's own next hop overhears a path response. | `NoLoopFromPathResponse` | `NoLoopFromPathResponse` violated | 173,184 | 2 s |
| `Lora.overheard.fixed` | F6: on a shared channel the responder's own next hop overhears a path response. With all proposed fixes. | `NoLoopFromPathResponse` | `NoLoopFromPathResponse` violated | 66,435 | 2 s |
| `Lora.priority` | announces overtake path requests in the inbound queue. | pass | no violation (bounded) | 322.0M | 1500 s |
| `Lora.roaming` | c's LoRa interface in roaming mode. | pass | passes | 9.5M | 87 s |
| `Lora.roaming.fixed` | c's LoRa interface in roaming mode. With all proposed fixes. | pass | passes | 10.4M | 48 s |
| `Ring.baseline` | two ways round, nothing lost: no loops, every node learns the newest announce. | pass | passes | 113.5M | 686 s |
| `Ring.baseline.fixed` | two ways round, nothing lost: no loops, every node learns the newest announce. With all proposed fixes. | pass | passes | 48.8M | 300 s |
| `Ring.lossy` | two ways round, one loss and one path request. | pass | no violation (bounded) | 210.2M | 1500 s |
| `Ring.lossy.fixed` | two ways round, one loss and one path request. With all proposed fixes. | pass | no violation (bounded) | 161.9M | 1500 s |
| `Ring.rebalance` | link proofs rewrite hop counts. | pass | passes | 2.3M | 19 s |
| `Ring.rebalance.fixed` | link proofs rewrite hop counts. With all proposed fixes. | pass | passes | 2.3M | 20 s |
| `Ring.repair-expire` | an expiry, then the next announce. | pass | no violation (bounded) | 239.7M | 1501 s |
| `Ring.repair-expire.fixed` | an expiry, then the next announce. With all proposed fixes. | pass | no violation (bounded) | 207.8M | 1500 s |
| `Ring.repair-loss` | a loss, then the next announce. | pass | no violation (bounded) | 236.2M | 1500 s |
| `Ring.repair-loss.fixed` | a loss, then the next announce. With all proposed fixes. | pass | passes | 304.6M | 1263 s |
| `Ring.repair-restart` | a crash, then the next announce. | pass | no violation (bounded) | 230.9M | 1501 s |
| `Ring.repair-restart.fixed` | a crash, then the next announce. With all proposed fixes. | pass | no violation (bounded) | 261.6M | 1501 s |
| `Ring.repair-unresp` | a failed link, then the next announce. | pass | no violation (bounded) | 285.4M | 1500 s |
| `Ring.repair-unresp.fixed` | a failed link, then the next announce. With all proposed fixes. | pass | no violation (bounded) | 277.0M | 1501 s |
| `Ring.requests` | F9: a second path request overwrites the held announce. | `ConvergedWhenQuiet` | `ConvergedWhenQuiet` violated | 1.7M | 20 s |
| `Ring.requests.fixed` | F9: a second path request overwrites the held announce. With all proposed fixes. | `ConvergedWhenQuiet` | `ConvergedWhenQuiet` violated | 1.4M | 20 s |
| `Ring.restore` | crashed transport nodes reload their saved path table (F5 when nothing was saved). | `NoLoop` | `NoLoop` violated | 3,046 | 1 s |

## Mutation tests

Each mutant is one deliberate bug in the model, switched on by the `Mutant`
constant. A mutant is *killed* when some check fails with it; a survivor
means either the bug cannot matter in these networks, or the properties are
blind to it.

The nine mutants: `no-hop-increment` (hops not counted),
`accept-older` (an older announce replaces a path), `no-requestor-check`
(a path request answered even when the asker is the responder's next hop),
`rebroadcast-pr` (path responses passed on), `drop-held` (the held announce
forgotten after a path response), `seen-is-new` (every copy of an announce
treated as new), `wrong-next-hop` (the next hop set to the destination),
`more-retries` (one retry more) and `no-tag-dedup` (path request tags not
remembered).

Each column is a small check that passes on the reference model (`none`);
an entry in bold names the invariant that caught the mutant. At most 20
minutes per run; "bounded" is a survivor that ran out of time.

| Mutant | `Diamond.m-baseline` | `Diamond.m-gateway-pr` | `Line.m-baseline` | `Line.m-held` | `Line.m-restart-pr` | `Line.m-unresp` | `Lora.m-gateway` |
|---|---|---|---|---|---|---|---|
| `none` | passes | passes | passes | passes | passes | passes | passes |
| `no-hop-increment` | **HopsAtLeastDistance** | **HopsAtLeastDistance** | **HopsAtLeastDistance** | **HopsAtLeastDistance** | **HopsAtLeastDistance** | **HopsAtLeastDistance** | **HopsAtLeastDistance** |
| `wrong-next-hop` | **NextHopAdjacent** | **NextHopAdjacent** | **NextHopAdjacent** | **NextHopAdjacent** | **NextHopAdjacent** | **NextHopAdjacent** | **NextHopAdjacent** |
| `more-retries` | **NoStorm** | **NoStorm** | **NoStorm** | **NoStorm** | **NoStorm** | **NoStorm** | survived (bounded) |
| `accept-older` | survived | survived | survived | **ConvergedWhenQuiet** | survived | survived | survived |
| `drop-held` | survived | survived | survived | **ConvergedWhenQuiet** | survived | survived | survived |
| `rebroadcast-pr` | survived | survived | survived | **NoLoop** | **NoLoopFromPathResponse** | **NoLoop** | survived (bounded) |
| `no-requestor-check` | survived | survived | survived | survived | **NoLoopFromPathResponse** | survived | survived (bounded) |
| `seen-is-new` | survived | survived | survived | survived | survived | survived | survived (bounded) |
| `no-tag-dedup` | survived | survived | survived | survived | survived | survived | survived (bounded) |

- **Caught wherever it can happen:** `no-hop-increment`
  (`HopsAtLeastDistance`), `wrong-next-hop` (`NextHopAdjacent`),
  `more-retries` (`NoStorm`, wherever the transmission counter is on).
- **Caught where the network reaches the changed code:** `accept-older` and
  `drop-held` need a path request while the announce waits (`m-held`);
  `rebroadcast-pr` needs a path response; `no-requestor-check` needs a node
  that asks its own next hop, after a restart (`m-restart-pr`): the check
  exists to prevent exactly that loop.
- **Never caught:**
  - `seen-is-new` is equivalent wherever it changes the model. A copy of
    an announce the path already has is never newer than the path, so it
    is rejected anyway. The one branch where it matters, an expired path
    not yet culled, loops in the reference too, one step later (F5).
  - `no-tag-dedup`: no property bounds path request traffic. Here only the
    destination gets the same request twice, and its extra answer is a new
    announce, which `NoStorm` counts as legitimate. A blind spot of the
    properties.
- Ring has no mutation suite: with two ways round, every survivor ran out of
  time, and the same mutants are tested on the networks above.

## Limits

- **Small networks, small budgets.** Four instances, one destination, at
  most two or three announces, and one or two faults of each kind per
  check. A bug that needs a larger network or a longer run is missed.
  Every finding so far needed at most four instances and three faults.
- **Timers are not modelled.** Anything that waits for a timer can happen at
  any later step, so the model allows orderings the code never takes (and
  finds no less because of that). Findings are replayed on the real code to
  rule out orderings that need impossible timings.
- **Bounded checks.** 14 checks ran out of time without a violation; a bug
  needing an ordering they did not reach would be missed there.
- **Not checked against the code:** the inbound queue's priority, the
  link-proof hop rewrite, the destination's clock going back, and a queued
  announce going stale; ingress control only through F8's replay. The random
  runs keep ingress control off, handle packets as they arrive, and set no
  clock back.
- **Restore.** A loop caused by restoring a saved table alone is not checked
  (`Ring.restore` finds F5 first).
- **Traffic.** No property bounds path request traffic (`no-tag-dedup`
  above).
- **What the harness changes:** threads run to completion when the harness
  ticks a node, the inbound queue is off, and interfaces are fake. The
  routing code itself is the reference's.
