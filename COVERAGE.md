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

Being regenerated against the final model: `scripts/trace-coverage.py`
after all 168 runs are checked again (`harness.conformance --recheck`).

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

The full suite is running. So far every check that has finished gives its
expected result: each finding's check (F1 to F7), the Line and Diamond
baselines with and without the fixes, and the F4 and F7 fixes.

## Mutation tests

Each mutant is one deliberate bug in the model, switched on by the `Mutant`
constant. A mutant is *killed* when some check fails with it; a survivor
means either the bug cannot matter in these networks, or the properties are
blind to it.

Running. The nine mutants: `no-hop-increment` (hops not counted),
`accept-older` (an older announce replaces a path), `no-requestor-check`
(a path request answered even when the asker is the responder's next hop),
`rebroadcast-pr` (path responses passed on), `drop-held` (the held announce
forgotten after a path response), `seen-is-new` (every copy of an announce
treated as new), `wrong-next-hop` (the next hop set to the destination),
`more-retries` (one retry more) and `no-tag-dedup` (path request tags not
remembered).

## Limits

- **Small networks, small budgets.** Four instances, one destination, at
  most two or three announces, and one or two faults of each kind per
  check. A bug that needs a larger network or a longer run is missed.
  Every finding so far needed at most four instances and three faults.
- **Timers are not modelled.** Anything that waits for a timer can happen at
  any later step, so the model allows orderings the code never takes (and
  finds no less because of that). Findings are replayed on the real code to
  rule out orderings that need impossible timings.
- **Not checked against the code:** ingress control, the inbound queue's
  priority, the link-proof hop rewrite, the destination's clock going back,
  and a queued announce going stale. The harness turns ingress control off
  and handles packets as they arrive, and it sets no clock back.
- **What the harness changes:** threads run to completion when the harness
  ticks a node, the inbound queue is off, and interfaces are fake. The
  routing code itself is the reference's.
