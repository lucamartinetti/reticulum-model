# reticulum-model

A TLA+ model of Reticulum's routing control plane, written rule by rule from
the reference implementation (RNS 1.6.1, commit `f55c0c6`), and checked with
TLC to find orderings of events where routing goes wrong.

What it found so far is in [FINDINGS.md](FINDINGS.md). Findings come from
the model, and each is then replayed on the real code: running reference
instances, unmodified routing code, with a harness choosing the order of
events.

How far the model can be trusted is in [COVERAGE.md](COVERAGE.md): random
runs of the real code checked step by step against the model, which parts of
the model and of the code those runs went through, and deliberate bugs the
properties catch.

## Running it

Java 17+ and `curl`. Nothing is installed globally.

```sh
scripts/fetch-tools.sh       # TLA+ tools v1.8.0 + CommunityModules, checked by SHA-256
scripts/fetch-ref.sh         # the reference source at f55c0c6 into ref/ (read by people, run by the harness)
scripts/gen-checks.py        # writes the checks (specs/*.cfg, specs/mutants/, specs/trace/)
scripts/check.sh             # every check in specs/*.cfg against its expected result
scripts/check.sh specs/MC_Line.held.cfg          # one check
scripts/tlc.sh specs/MC_Line.held.cfg            # TLC itself, full output
scripts/mutants.sh           # the mutation tests (COVERAGE.md)
```

`check.sh` writes TLC's output to `runs/<check>.out` and any counterexample, one
line per step, to `runs/<check>.trace.txt` (made by `scripts/trace.py` from
TLC's JSON trace). `CHECK_TIMEOUT=<seconds>` stops a check that runs too
long: a check meant to pass is then reported as `bounded`, with the states
TLC got through. `TLC_WORKERS` sets TLC's threads. The whole suite takes
about seven hours on 12 cores with a 25-minute limit per check.

## Layout

- `specs/Routing.tla`: the model. Every rule has the `Transport.py` line it
  comes from in a comment.
- `specs/MC_<topology>.tla`: a network: instances, media, which are transport
  nodes, interface modes, slow media.
- `specs/MC_<topology>.<check>.cfg`: one check: budgets (how many losses,
  restarts, path requests, ...), the features switched on, the invariants,
  and an `EXPECT:` line.
- `specs/*.fixed.cfg`: the same check with the proposed fixes switched on
  (the `Fixes` constant; `{}` is the reference behaviour).
- `specs/mutants/`: checks with one deliberate bug in the model (`Mutant`).
- `specs/Trace.tla`, `specs/Trace<topology>.tla`, `specs/trace/`: the model
  following a logged run of the real code (below).
- All `.cfg` files and the `MC_`/`Trace` modules are written by
  `scripts/gen-checks.py`: change the table there, not the files.
- `harness/`: the replay harness (below). `scenarios.py` has one scenario
  per finding, following its counterexample step by step; `fuzz.py` and
  `conformance.py` are the random runs.

## Replaying on the real code

A counterexample is only as good as the model, so each finding is also
replayed on the reference itself. Python 3 (tested with 3.14).

```sh
scripts/fetch-ref.sh
scripts/setup-harness.sh                  # .venv with the reference's pinned dependencies
.venv/bin/python -m harness.repro         # every scenario
.venv/bin/python -m harness.repro F3 F3-control
```

Each node is one Reticulum instance in its own process, started from
`ref/Reticulum` with transport on or off as in the model, and joined to the
others by harness interfaces instead of real ones. Nothing moves on its own:

- a packet an instance sends waits in a first-in-first-out queue per sender,
  medium and receiver, until the scenario delivers it or drops it (a loss);
- `Transport.jobs()` (rebroadcasts and retries, path request answers, link
  and path timeouts) runs only when the scenario ticks that instance, after
  moving its clock forward by the given seconds; the threads it starts to
  send are waited for;
- a crash kills the process and starts it again on the same directory, so
  the identity stays and the tables saved at a clean shutdown are not there.

What differs from a normal start, all in `harness/node.py`: `time.time()`
inside RNS reads a clock the harness can move; the job loop runs on demand
instead of every 250 ms, and so does the announce cap's queue (`release`);
inbound packets are handled at once (`Transport.USE_INBOUND_QUEUE = False`,
a switch the reference has); ingress control is off, except where a
scenario puts an interface into an announce burst (F8). Interfaces run at
10 Mbit/s, or at 1000 bit/s where a run makes a medium slow, so that the
announce cap queues rebroadcasts. Interface modes and the announce rate
limit are set as in a config file. The routing code is the reference's,
unchanged.

Besides delivering, losing and ticking, a run can: let a link fail (a link
table entry towards the next hop that never gets its proof, so the next tick
marks the path unresponsive and sends the rediscovery request), save the
path table as at a clean shutdown (a crash after it restores it), and let an
hour pass (rate limits end, paths on access-point interfaces expire).

A scenario ends by reading the real tables (path, announce, held announces)
and, for loops, by sending a data packet and following it hop by hop. It
prints each step and `REPRODUCED` or `NOT REPRODUCED`, and writes the steps to
`runs/repro-<ID>.txt`. A `-control` scenario is the same without the trigger;
"reproduced" there means routing worked normally.

## Checking the model against the real code

```sh
.venv/bin/python -m harness.conformance --topologies line lora ring --seeds 1-6 --steps 70 --jobs 4
.venv/bin/python -m harness.conformance ... --recheck    # model changed: check the same logs again
HARNESS_COVERAGE=$PWD/runs/coverage/.coverage .venv/bin/python -m harness.conformance ...
scripts/trace-coverage.py        # which parts of the model the runs went through
scripts/code-coverage.py --missing   # which lines of the modelled code ran
```

`harness/fuzz.py` drives a network of real instances with random steps
(deliver, lose, tick, announce, request a path, crash, fail a link, save,
release the cap queue, wait), and after each step logs the step and every
instance's tables to `runs/traces/<topology>-<seed>.ndjson`.
`specs/Trace.tla` then has TLC look for a run of the model that takes the
same steps and is in the same state after each one; a run it cannot follow
gets `runs/traces/<name>.diff.txt` with the first step it could not match.
The topologies (`harness/fuzz.py`) are the model's networks with different
interface modes, slow media and transport settings.

## How the model sees a network

- **One destination.** One instance (`Dest`) hosts it and announces. Every
  other instance keeps a path table entry, an announce table entry and a held
  announce for it.
- **Media.** An interface is a medium: a set of instances that hear each
  other. A TCP or point-to-point link is a medium of two; a LoRa channel is a
  medium of many (`Shared`). Packets travel in first-in-first-out channels per
  sender, medium and receiver, so an instance's own packets arrive in the
  order it sent them, while different senders interleave freely.
- **Time.** Timers are not modelled. Anything that waits for a timer (the
  0–0.5 s rebroadcast delay, the 5.5 s retry, the 0.4 s path request grace,
  path expiry) can happen at any later step. Where the code compares "now"
  with a deadline (`now < retransmit timeout` at `Transport.py:2585`), both
  outcomes are explored. The destination's clock (whole seconds, it goes into
  the random blob) is modelled: it ticks, and can be set back.
- **Faults are budgeted.** Losses, path expiries, "unresponsive" marks,
  restarts (crash: tables lost), clock steps back and path requests each have
  a maximum per check, so the state space stays finite and each
  counterexample says exactly which faults it needed.

## Properties

- `NoLoop`: following next hops from any instance never comes back to it.
- `NextHopForwards`: every next hop forwards: it is the destination or a
  transport node (others drop packets that are not for them).
- `ConvergedWhenQuiet`: with nothing lost, expired, restarted, set back or
  rate-limited, once nothing is in flight every instance an announce can
  reach has heard the destination's newest broadcast announce (or a newer
  one).
- `RepairedByNextAnnounce`: whatever went wrong before, once the destination
  announces after the last fault and the network is quiet again, there is no
  loop and every reachable instance has that announce.
- `NoForeignCancel`: a pending rebroadcast is only cancelled by hearing a copy
  of the same announce.
- `NoLoopFromPathResponse`: no loop is closed by an entry learned from a path
  response.
- `NoStorm`: an instance sends an announce at most twice (first send and one
  retry), plus one answer per path request, again after each fault that makes
  it forget.
- `NextHopAdjacent`, `HopsAtLeastDistance`, `TypeOK`: sanity: a next hop is
  on the interface the path came in on; no path is shorter than the network
  allows.

## Not modelled

Each of these is a simplification. A counterexample can still be real, but
the model can miss behaviours that need one of these:

- gravity and hop limiters, blocked destination types, announce stamps;
- local clients and shared instances, tunnels, IFAC, egress limits;
- links, data packets and proofs as such: loops and black holes are read off
  the path tables; a failed link is modelled only as its effect (the
  unresponsive mark and the rediscovery request);
- the 64-blob limit per path entry, the packet hash list across restarts;
- more than one destination: the announce cap and the rate limit are only
  exercised by one destination's announces.

Modelled, but not checked against the real code by the random runs:
inbound priority, the link-proof hop rewrite, the destination's clock going
back, and ingress control (only F8's replay turns it on). See
[COVERAGE.md](COVERAGE.md).

## Licence

MIT, see [LICENSE](LICENSE). The Reticulum source is not part of this
repository; `scripts/fetch-ref.sh` fetches it for reading.
