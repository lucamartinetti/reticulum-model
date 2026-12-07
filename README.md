# reticulum-model

A TLA+ model of Reticulum's routing control plane, written rule by rule from
the reference implementation (RNS 1.6.1, commit `f55c0c6`), and checked with
TLC to find orderings of events where routing goes wrong.

What it found so far is in [FINDINGS.md](FINDINGS.md). Findings come from
the model, and each is then replayed on the real code: running reference
instances, unmodified routing code, with a harness choosing the order of
events.

## Running it

Java 17+ and `curl`. Nothing is installed globally.

```sh
scripts/fetch-tools.sh       # TLA+ tools v1.8.0 + CommunityModules, checked by SHA-256
scripts/fetch-ref.sh         # the reference source at f55c0c6 into ref/ (read by people, run by the harness)
scripts/check.sh             # every check in specs/*.cfg against its expected result
scripts/check.sh specs/MC_Line.held.cfg          # one check
scripts/tlc.sh specs/MC_Line.held.cfg            # TLC itself, full output
```

`check.sh` writes TLC's output to `runs/<check>.out` and any counterexample, one
line per step, to `runs/<check>.trace.txt` (made by `scripts/trace.py` from
TLC's JSON trace).

## Layout

- `specs/Routing.tla`: the model. Every rule has the `Transport.py` line it
  comes from in a comment.
- `specs/MC_<topology>.tla`: a network: instances, media, which are transport
  nodes.
- `specs/MC_<topology>.<check>.cfg`: one check: budgets (how many losses,
  restarts, path requests, ...), the invariants, and an `EXPECT:` line.
- `specs/*.fixed.cfg`: the same check with the proposed fixes switched on
  (the `Fixes` constant; `{}` is the reference behaviour).
- `harness/`: the replay harness (below). `scenarios.py` has one scenario
  per finding, following its counterexample step by step.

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
instead of every 250 ms; inbound packets are handled at once
(`Transport.USE_INBOUND_QUEUE = False`, a switch the reference has); the
interfaces run at 10 Mbit/s with ingress control off, so the announce cap
never holds anything back. The routing code is the reference's, unchanged.

A scenario ends by reading the real tables (path, announce, held announces)
and, for loops, by sending a data packet and following it hop by hop. It
prints each step and `REPRODUCED` or `NOT REPRODUCED`, and writes the steps to
`runs/repro-<ID>.txt`. A `-control` scenario is the same without the trigger;
"reproduced" there means routing worked normally.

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
- `ConvergedWhenQuiet`: with nothing lost, expired, restarted or set back,
  once nothing is in flight every instance an announce can reach has heard
  the destination's newest broadcast announce (or a newer one).
- `NoForeignCancel`: a pending rebroadcast is only cancelled by hearing a copy
  of the same announce.
- `NoLoopFromPathResponse`: no loop is closed by an entry learned from a path
  response.

## Not modelled yet

Each of these is a simplification. A counterexample can still be real, but
the model can miss behaviours that need one of these:

- interface modes other than `full`; gravity (all interfaces equal);
- announce rate limits, the per-interface announce cap and its queue (on the
  real code a queued announce can be overtaken by a path response, which the
  FIFO channels here do not allow), ingress control;
- recursive (discovery) path requests, local clients and shared instances,
  tunnels, IFAC;
- links, data packets and proofs: loops and black holes are read off the path
  tables, not from forwarded packets;
- the 64-blob limit per path entry, the packet hash list, persistence of
  tables across a clean shutdown (a restart here is a crash).

## Licence

MIT, see [LICENSE](LICENSE). The Reticulum source is not part of this
repository; `scripts/fetch-ref.sh` fetches it for reading.
