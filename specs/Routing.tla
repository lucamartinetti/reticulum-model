------------------------------ MODULE Routing ------------------------------
(***************************************************************************)
(* The routing control plane of Reticulum 1.6.1 (markqvist/Reticulum,      *)
(* commit f55c0c6), for ONE announced destination.                         *)
(*                                                                         *)
(* Line numbers in comments refer to RNS/Transport.py at that commit       *)
(* unless another file is named.                                           *)
(*                                                                         *)
(* Modelled: announce origination, acceptance into the path table (incl.   *)
(* the early prefilter), rebroadcast with one retry, the two "heard it     *)
(* passed on" cancellations, dedup interfaces, path requests and their     *)
(* answers (incl. the held-announce swap), path expiry and culling, the    *)
(* unresponsive mark, node restarts that lose state, packet loss, and the  *)
(* destination's clock (emission time, whole seconds).                     *)
(*                                                                         *)
(* Left out for now (see README): interface modes other than "full",       *)
(* gravity, announce rate limits and caps, ingress control, recursive      *)
(* (discovery) path requests, local clients / shared instances, links,     *)
(* data packets. Timers are not modelled: anything that waits for a timer  *)
(* may happen at any later step.                                           *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS
    Nodes,           \* every Reticulum instance in the network
    Dest,            \* the instance that hosts the announced destination
    TransportNodes,  \* instances with enable_transport = Yes
    Media,           \* interfaces, each seen as a broadcast domain
    Attach,          \* [Media -> SUBSET Nodes]: which instances are on a medium
    Shared,          \* media that are shared radio channels (shared_medium)
    MaxClock,        \* Dest's clock runs 1..MaxClock (emission seconds)
    MaxIds,          \* at most this many announces are ever emitted by Dest
    MaxLoss,         \* at most this many packets are lost
    MaxExpire,       \* at most this many path expiries (timeout or expire_path)
    MaxUnresp,       \* at most this many "path unresponsive" marks
    MaxRestarts,     \* at most this many node restarts that lose state
    MaxClockBack,    \* at most this many times Dest's clock goes backwards
    MaxPR,           \* at most this many path requests are sent
    MaxHops,         \* state constraint only: hop counts beyond this are not explored
    DistinctSeconds, \* TRUE: Dest never emits two announces in the same second
    Fixes,           \* proposed changes to switch on; {} is the reference behaviour:
                     \*   "pass-on-after-pr"   F1/F2: a broadcast copy of an announce known
                     \*                        only from a path response is passed on
                     \*   "feasible-unresp"    F3: an unresponsive path takes the same
                     \*                        announce only from a strictly closer neighbour
                     \*   "same-announce"      F4: only a copy of the same announce ends a
                     \*                        pending rebroadcast
    None             \* model value: "no entry"

ASSUME Dest \in Nodes /\ TransportNodes \subseteq Nodes /\ Shared \subseteq Media

PATHFINDER_R           == 1   \* :167 retransmit retries
LOCAL_REBROADCASTS_MAX == 2   \* :175

VARIABLES
    clock,       \* Dest's clock (int(time.time()) in Destination.announce, Destination.py:333)
    nextId,      \* id of the next announce Dest emits (stands for its random blob)
    latestBcast, \* emission time of Dest's newest broadcast (non path-response) announce, 0 = none
    path,        \* [Nodes -> path table entry | None]                       :2815
    at,          \* [Nodes -> announce table entry | None]                   :2735
    held,        \* [Nodes -> held announce table entry | None]             :4078
    prPending,   \* [Nodes -> BOOLEAN]: Transport.path_requests has Dest     :3934
    prSeen,      \* [Nodes -> SUBSET ids]: path request tags already handled :2191
    chan,        \* [Links -> Seq(packet)]: packets in flight, in order per sender, medium, receiver
    losses, expiries, unresps, restarts, clockBacks, prs,  \* budgets used
    foreignCancel \* history: a pending rebroadcast was cancelled by hearing a different announce

vars == <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, chan,
          losses, expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

-----------------------------------------------------------------------------
(* Packets *)

\* An announce: id = its random blob, em = emission time inside the blob,
\* hops as on the wire, tid = transport id in the header (None for HEADER_1),
\* ctx = "pr" for context PATH_RESPONSE.
Ann(id, em, hops, tid, ctx) ==
    [kind |-> "ann", id |-> id, em |-> em, hops |-> hops, tid |-> tid, ctx |-> ctx]

\* A path request for Dest: a unique tag and the requestor's transport identity
\* (always included, :3922).
PR(tag, tid) == [kind |-> "pr", id |-> tag, tid |-> tid]

MediaOf(n) == {m \in Media : n \in Attach[m]}

\* One FIFO channel per sender, medium and receiver: an instance's own packets
\* arrive in the order it sent them; different senders interleave freely.
Links == {l \in UNION {{<<s, m, r>> : s \in Attach[m], r \in Attach[m]} : m \in Media} : l[1] # l[3]}

\* Transport.transmit on each medium in ms: every other instance on it hears it.
Send(c, n, ms, pkt) ==
    [l \in Links |-> IF l[1] = n /\ l[2] \in ms THEN Append(c[l], pkt) ELSE c[l]]

Pop(c, l) == [c EXCEPT ![l] = Tail(@)]

Msg(l) == [from |-> l[1], med |-> l[2], to |-> l[3], pkt |-> Head(chan[l])]

-----------------------------------------------------------------------------
(* Random blobs kept in a path entry: a sequence of [id, em] in arrival order *)

Max2(a, b) == IF a >= b THEN a ELSE b

BlobIds(s) == {s[i].id : i \in 1..Len(s)}

\* timebase_from_random_blobs, :4447
Timebase(s) ==
    LET f[i \in 0..Len(s)] == IF i = 0 THEN 0 ELSE Max2(f[i-1], s[i].em)
    IN  f[Len(s)]

\* The inline loop at :2647-2649, which stops at the first running maximum
\* that reaches the announce's own emission time.
PathAnnounceEmitted(s, em) ==
    LET f[i \in 0..Len(s)] ==
            IF i = 0 THEN 0
            ELSE IF f[i-1] >= em THEN f[i-1] ELSE Max2(f[i-1], s[i].em)
    IN  f[Len(s)]

-----------------------------------------------------------------------------
(* Initial state *)

Init ==
    /\ clock = 1
    /\ nextId = 1
    /\ latestBcast = 0
    /\ path = [n \in Nodes |-> None]
    /\ at = [n \in Nodes |-> None]
    /\ held = [n \in Nodes |-> None]
    /\ prPending = [n \in Nodes |-> FALSE]
    /\ prSeen = [n \in Nodes |-> {}]
    /\ chan = [l \in Links |-> <<>>]
    /\ losses = 0 /\ expiries = 0 /\ unresps = 0 /\ restarts = 0 /\ clockBacks = 0 /\ prs = 0
    /\ foreignCancel = FALSE

-----------------------------------------------------------------------------
(* Dest *)

\* Destination.announce(): a new random blob stamped with the current second,
\* sent on every interface with hops 0 and no transport header.
DestAnnounce ==
    /\ nextId <= MaxIds
    /\ chan' = Send(chan, Dest, MediaOf(Dest), Ann(nextId, clock, 0, None, "none"))
    /\ nextId' = nextId + 1
    /\ latestBcast' = clock
    /\ clock' = IF DistinctSeconds THEN clock + 1 ELSE clock
    /\ UNCHANGED <<path, at, held, prPending, prSeen, losses, expiries, unresps,
                   restarts, clockBacks, prs, foreignCancel>>

Tick ==
    /\ clock < MaxClock
    /\ clock' = clock + 1
    /\ UNCHANGED <<nextId, latestBcast, path, at, held, prPending, prSeen, chan,
                   losses, expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

\* A device without a real-time clock restarts, or NTP steps the clock back.
ClockBack ==
    /\ clockBacks < MaxClockBack
    /\ \E c \in 1..(clock - 1) : clock' = c
    /\ clockBacks' = clockBacks + 1
    /\ UNCHANGED <<nextId, latestBcast, path, at, held, prPending, prSeen, chan,
                   losses, expiries, unresps, restarts, prs, foreignCancel>>

-----------------------------------------------------------------------------
(* Receiving an announce at instance n (preprocess_inbound, then _inbound) *)

\* Early prefilter, :2131-2144 with announce_prefilter :4463-4480.
\* Gravity is equal on all interfaces here, so the gravity clause never fires.
Prefiltered(n, p) ==
    /\ path[n] # None
    /\ p.ctx # "pr"
    /\ ~prPending[n]
    /\ at[n] = None
    /\ LET tb == Timebase(path[n].blobs)
       IN  /\ ~(p.em > tb \/ (p.em = tb /\ path[n].unresp))
           \* proposed F1/F2: let a broadcast copy through to the decision
           /\ ~("pass-on-after-pr" \in Fixes /\ path[n].pkt.ctx = "pr"
                 /\ p.ctx = "none" /\ p.em >= tb)

\* :2566-2590: hearing another node's copy may end our pending rebroadcast.
\* `early` stands for "now < retransmit timeout" (:2585), which depends on timing.
Removes(n, p, h, early) ==
    /\ p.tid # None /\ n \in TransportNodes /\ at[n] # None
    /\ LET e == at[n]
           lcl == IF h - 1 = e.hops THEN e.lclrb + 1 ELSE e.lclrb
       IN  /\ ("same-announce" \in Fixes => p.id = e.ann.id)
           /\ \/ (h - 1 = e.hops /\ e.retries > 0 /\ lcl >= LOCAL_REBROADCASTS_MAX)
              \/ (h - 1 = e.hops + 1 /\ e.retries > 0 /\ early)

AfterHeard(n, p, h, early) ==
    IF p.tid = None \/ n \notin TransportNodes \/ at[n] = None THEN at[n]
    ELSE IF Removes(n, p, h, early) THEN None
    ELSE IF h - 1 = at[n].hops /\ ("same-announce" \in Fixes => p.id = at[n].ann.id)
         THEN [at[n] EXCEPT !.lclrb = @ + 1]
    ELSE at[n]

\* :2610-2690: should the announce go into the path table?
\* Result: [add, ins] where ins = table_insertion_only.
Decide(n, p, h) ==
    LET pe == path[n] IN
    IF pe = None THEN [add |-> TRUE, ins |-> FALSE]
    ELSE
      LET tb   == Timebase(pe.blobs)
          seen == p.id \in BlobIds(pe.blobs)
      IN
      \* proposed F1/F2: known only from a path response, now heard as a broadcast
      IF "pass-on-after-pr" \in Fixes /\ pe.pkt.ctx = "pr" /\ p.ctx = "none" /\ p.em >= tb
      THEN [add |-> TRUE, ins |-> FALSE]
      ELSE IF h <= pe.hops
      THEN IF ~seen /\ p.em > tb THEN [add |-> TRUE, ins |-> FALSE]
           \* proposed F3: the same announce, from a different and strictly closer neighbour
           ELSE IF "feasible-unresp" \in Fixes /\ pe.unresp /\ p.em = tb /\ p.tid # pe.nh
                THEN [add |-> TRUE, ins |-> TRUE]
           ELSE [add |-> FALSE, ins |-> FALSE]
      ELSE
        LET pae == PathAnnounceEmitted(pe.blobs, p.em) IN
        IF pe.expired          THEN [add |-> ~seen, ins |-> FALSE]
        ELSE IF p.em > pae     THEN [add |-> ~seen, ins |-> FALSE]
        ELSE IF p.em = pae /\ pe.unresp /\ "feasible-unresp" \notin Fixes
                               THEN [add |-> TRUE, ins |-> TRUE]
        ELSE [add |-> FALSE, ins |-> FALSE]

NewATEntry(p, h) ==
    [ann |-> [id |-> p.id, em |-> p.em, ctx |-> p.ctx], hops |-> h, retries |-> 0,
     lclrb |-> 0, block |-> FALSE, attached |-> None, dedup |-> {}]

RecvAnn(l) ==
    LET msg == Msg(l)
        n == msg.to
        m == msg.med
        p == msg.pkt
        h == p.hops + 1                                   \* :2114
    IN
    /\ chan[l] # <<>>
    /\ p.kind = "ann"
    /\ chan' = Pop(chan, l)
    /\ IF n = Dest \/ Prefiltered(n, p)
       THEN UNCHANGED <<path, at, foreignCancel>>
       ELSE \E early \in BOOLEAN :
         LET at1 == AfterHeard(n, p, h, early)
             d   == Decide(n, p, h)
             pe  == path[n]
             blobs == IF pe = None THEN <<[id |-> p.id, em |-> p.em]>>
                      ELSE IF p.id \in BlobIds(pe.blobs) THEN pe.blobs
                      ELSE Append(pe.blobs, [id |-> p.id, em |-> p.em])
         IN
         /\ foreignCancel' = (foreignCancel \/
                (at[n] # None /\ Removes(n, p, h, early) /\ at[n].ann.id # p.id))
         /\ IF d.add
            THEN
              /\ path' = [path EXCEPT ![n] =
                    [nh |-> IF p.tid = None THEN Dest ELSE p.tid,   \* received_from :2593
                     hops |-> h, blobs |-> blobs,
                     pkt |-> [id |-> p.id, em |-> p.em, ctx |-> p.ctx],
                     med |-> m, expired |-> FALSE, unresp |-> FALSE]]
              \* :2722-2748 (a transport node re-broadcasts what it accepted,
              \* path responses excepted)
              /\ at' = [at EXCEPT ![n] =
                    IF n \in TransportNodes /\ p.ctx # "pr" /\ ~d.ins
                    THEN NewATEntry(p, h) ELSE at1]
            ELSE
              /\ path' = path
              \* :2692-2695: remember non-shared interfaces that already have it
              /\ at' = [at EXCEPT ![n] =
                    IF at1 # None /\ at1.ann.id = p.id /\ at1.ann.ctx = p.ctx /\ m \notin Shared
                    THEN [at1 EXCEPT !.dedup = @ \cup {m}] ELSE at1]
    /\ UNCHANGED <<clock, nextId, latestBcast, held, prPending, prSeen,
                   losses, expiries, unresps, restarts, clockBacks, prs>>

-----------------------------------------------------------------------------
(* Receiving a path request at instance n (path_request, :3986) *)

RecvPR(l) ==
    LET msg == Msg(l)
        n == msg.to
        m == msg.med
        r == msg.pkt
        new == r.id \notin prSeen[n]                      \* :2191 tag dedup
        \* :4022 the local destination answers with a fresh announce on the
        \* requesting interface only
        destAnswers == new /\ n = Dest /\ nextId <= MaxIds
    IN
    /\ chan[l] # <<>>
    /\ r.kind = "pr"
    /\ chan' = IF destAnswers THEN Send(Pop(chan, l), Dest, {m}, Ann(nextId, clock, 0, None, "pr"))
               ELSE Pop(chan, l)
    /\ IF ~new
       THEN UNCHANGED <<prSeen, nextId, at, held>>
       ELSE
         /\ prSeen' = [prSeen EXCEPT ![n] = @ \cup {r.id}]
         /\ CASE destAnswers ->
                   /\ nextId' = nextId + 1
                   /\ UNCHANGED <<at, held>>
              [] n # Dest /\ n \in TransportNodes /\ path[n] # None /\ r.tid # path[n].nh ->
                   \* :4026-4085 answer from the path table with the cached announce,
                   \* sent once, only on the requesting interface; a waiting
                   \* announce is held and put back after this one is sent
                   /\ held' = [held EXCEPT ![n] = IF at[n] # None THEN at[n] ELSE @]
                   /\ at' = [at EXCEPT ![n] =
                         [ann |-> path[n].pkt, hops |-> path[n].hops,
                          retries |-> PATHFINDER_R, lclrb |-> 0, block |-> TRUE,
                          attached |-> m, dedup |-> {}]]
                   /\ UNCHANGED nextId
              [] OTHER -> UNCHANGED <<nextId, at, held>>
    /\ clock' = IF destAnswers /\ DistinctSeconds THEN clock + 1 ELSE clock
    /\ UNCHANGED <<latestBcast, path, prPending, losses, expiries, unresps, restarts,
                   clockBacks, prs, foreignCancel>>

-----------------------------------------------------------------------------
(* Announce table job, :965-1030 *)

Rebroadcast(n) ==
    LET e == at[n] IN
    /\ e # None
    /\ e.retries < 2
    /\ LET pkt == Ann(e.ann.id, e.ann.em, e.hops, n, IF e.block THEN "pr" ELSE "none")
           \* outbound :1745-1755: with an attached interface only that one;
           \* otherwise every interface not in the dedup set, and nothing at all
           \* if the path (next-hop interface) has gone meanwhile
           ms  == IF e.attached # None THEN {e.attached}
                  ELSE IF path[n] = None THEN {}
                  ELSE MediaOf(n) \ e.dedup
       IN  chan' = Send(chan, n, ms, pkt)
    /\ at' = [at EXCEPT ![n] = IF held[n] # None THEN held[n]
                               ELSE [e EXCEPT !.retries = @ + 1]]
    /\ held' = [held EXCEPT ![n] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, prPending, prSeen,
                   losses, expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

Complete(n) ==
    /\ at[n] # None
    /\ at[n].retries >= 2
    /\ at' = [at EXCEPT ![n] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, held, prPending, prSeen, chan,
                   losses, expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

-----------------------------------------------------------------------------
(* Path table maintenance and the environment *)

\* The entry times out (PATH_TIMEOUT, never-used linger) or expire_path() is
\* called (:3822); it stays in the table until the next cull.
Expire(n) ==
    /\ expiries < MaxExpire
    /\ path[n] # None /\ ~path[n].expired
    /\ path' = [path EXCEPT ![n].expired = TRUE]
    /\ expiries' = expiries + 1
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prPending, prSeen, chan,
                   losses, unresps, restarts, clockBacks, prs, foreignCancel>>

Cull(n) ==                                                 \* :1205
    /\ path[n] # None /\ path[n].expired
    /\ path' = [path EXCEPT ![n] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prPending, prSeen, chan,
                   losses, expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

\* A link through this path was never established (:1140-1162).
MarkUnresponsive(n) ==
    /\ unresps < MaxUnresp
    /\ n \in TransportNodes /\ path[n] # None /\ ~path[n].unresp
    /\ path' = [path EXCEPT ![n].unresp = TRUE]
    /\ unresps' = unresps + 1
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prPending, prSeen, chan,
                   losses, expiries, restarts, clockBacks, prs, foreignCancel>>

\* Power loss or crash: tables since the last save are gone.
Restart(n) ==
    /\ restarts < MaxRestarts
    /\ n # Dest
    /\ path' = [path EXCEPT ![n] = None]
    /\ at' = [at EXCEPT ![n] = None]
    /\ held' = [held EXCEPT ![n] = None]
    /\ prPending' = [prPending EXCEPT ![n] = FALSE]
    /\ restarts' = restarts + 1
    /\ UNCHANGED <<clock, nextId, latestBcast, prSeen, chan, losses, expiries, unresps,
                   clockBacks, prs, foreignCancel>>

\* An application (or link rediscovery) calls request_path (:3905):
\* one-hop broadcast on every interface.
RequestPath(n) ==
    /\ prs < MaxPR
    /\ n # Dest
    /\ chan' = Send(chan, n, MediaOf(n), PR(prs + 1, n))
    /\ prPending' = [prPending EXCEPT ![n] = TRUE]
    /\ prs' = prs + 1
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prSeen, losses,
                   expiries, unresps, restarts, clockBacks, foreignCancel>>

PRTimeout(n) ==                                            \* :1239 gate timeout
    /\ prPending[n]
    /\ prPending' = [prPending EXCEPT ![n] = FALSE]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prSeen, chan, losses,
                   expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

\* Any packet in flight may be lost (collision, noise, a dropped TCP connection).
Lose(l) ==
    /\ losses < MaxLoss
    /\ chan[l] # <<>>
    /\ \E i \in 1..Len(chan[l]) :
         chan' = [chan EXCEPT ![l] = SubSeq(@, 1, i - 1) \o SubSeq(@, i + 1, Len(@))]
    /\ losses' = losses + 1
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen,
                   expiries, unresps, restarts, clockBacks, prs, foreignCancel>>

-----------------------------------------------------------------------------

Next ==
    \/ DestAnnounce \/ Tick \/ ClockBack
    \/ \E l \in Links : RecvAnn(l)
    \/ \E l \in Links : RecvPR(l)
    \/ \E l \in Links : Lose(l)
    \/ \E n \in Nodes :
         \/ Rebroadcast(n) \/ Complete(n)
         \/ Expire(n) \/ Cull(n) \/ MarkUnresponsive(n) \/ Restart(n)
         \/ RequestPath(n) \/ PRTimeout(n)

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
(* Properties *)

\* Next hop of n towards Dest, as packets would be forwarded (:2381-2393).
Succ(n) == IF n = Dest \/ path[n] = None THEN None ELSE path[n].nh

\* Following next hops from n for k steps.
RECURSIVE Walk(_, _)
Walk(n, k) == IF k = 0 THEN n
              ELSE LET w == Walk(n, k - 1)
                   IN  IF w = None THEN None ELSE Succ(w)

\* A packet for Dest handed to n would come back to n.
OnLoop(n) == \E k \in 1..Cardinality(Nodes) : Walk(n, k) = n

NoLoop == \A n \in Nodes : ~OnLoop(n)

\* Instances an announce from Dest can reach: only transport nodes pass it on.
RECURSIVE ReachFrom(_)
ReachFrom(s) ==
    LET relays == {x \in s : x = Dest \/ x \in TransportNodes}
        nxt    == s \cup UNION {Attach[m] : m \in UNION {MediaOf(x) : x \in relays}}
    IN  IF nxt = s THEN s ELSE ReachFrom(nxt)

Reachable == ReachFrom({Dest}) \ {Dest}

Quiet == (\A l \in Links : chan[l] = <<>>) /\ \A n \in Nodes : at[n] = None /\ held[n] = None

Undisturbed == losses = 0 /\ expiries = 0 /\ unresps = 0 /\ restarts = 0 /\ clockBacks = 0

\* With nothing lost and nothing expired, once the network is quiet every
\* reachable instance knows Dest's newest broadcast announce (or a newer one).
ConvergedWhenQuiet ==
    (Quiet /\ Undisturbed /\ latestBcast > 0) =>
        \A n \in Reachable : path[n] # None /\ Timebase(path[n].blobs) >= latestBcast

\* A pending rebroadcast is only ended by hearing a copy of the same announce.
NoForeignCancel == ~foreignCancel

\* A loop closed by a path response: the "next hop is the requestor" check
\* (:4040) was meant to keep path responses from pointing back.
NoLoopFromPathResponse ==
    \A n \in Nodes : ~(OnLoop(n) /\ path[n].pkt.ctx = "pr")

\* Search bound, not a property of the protocol.
HopBound ==
    /\ \A n \in Nodes : path[n] = None \/ path[n].hops <= MaxHops
    /\ \A l \in Links : \A i \in 1..Len(chan[l]) :
         chan[l][i].kind # "ann" \/ chan[l][i].hops <= MaxHops

=============================================================================
