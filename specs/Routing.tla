------------------------------ MODULE Routing ------------------------------
(***************************************************************************)
(* The routing control plane of Reticulum 1.6.1 (markqvist/Reticulum,      *)
(* commit f55c0c6), for ONE announced destination.                         *)
(*                                                                         *)
(* Line numbers in comments refer to RNS/Transport.py at that commit       *)
(* unless another file is named.                                           *)
(*                                                                         *)
(* Always modelled: announce origination, acceptance into the path table   *)
(* (incl. the early prefilter), rebroadcast with one retry, the two "heard *)
(* it passed on" cancellations, dedup interfaces, path requests and their  *)
(* answers (incl. the held-announce swap and in-flight batching),         *)
(* recursive path requests, interface modes (full, access point, gateway,  *)
(* roaming, boundary), path expiry and culling, failed links (unresponsive *)
(* mark and rediscovery request), crashes, packet loss, and the            *)
(* destination's clock (emission time, whole seconds).                     *)
(*                                                                         *)
(* Switched on per check by Features:                                      *)
(*   "ratelimit"  per-destination announce rate limit at transport nodes   *)
(*   "restore"    a transport node reloads its last saved path table       *)
(*   "capqueue"   the announce cap queues rebroadcasts on slow interfaces  *)
(*   "ingress"    ingress control holds announces for unknown destinations *)
(*   "priority"   the inbound queue takes announces before path requests   *)
(*   "rebalance"  a link proof rewrites a path's hop count                 *)
(*                                                                         *)
(* Left out (see README): gravity, hop limiters, blocked destination       *)
(* types, stamps, local clients / shared instances, tunnels, IFAC, links   *)
(* and data packets as such, egress limits. Timers are not modelled:       *)
(* anything that waits for a timer may happen at any later step.           *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS
    Nodes,           \* every Reticulum instance in the network
    Dest,            \* the instance that hosts the announced destination
    TransportNodes,  \* instances with enable_transport = Yes
    Media,           \* interfaces, each seen as a broadcast domain
    Attach,          \* [Media -> SUBSET Nodes]: which instances are on a medium
    Shared,          \* media that are shared radio channels (shared_medium)
    Modes,           \* set of <<instance, medium, mode>> for interfaces not in mode
                     \*   "full": "ap", "gateway", "roaming" or "boundary"
    Capped,          \* slow media, where the announce cap can hold announces back
    MaxClock,        \* Dest's clock runs 1..MaxClock (emission seconds)
    MaxIds,          \* at most this many announces are ever emitted by Dest
    MaxLoss,         \* at most this many packets are lost
    MaxExpire,       \* at most this many path expiries (timeout or expire_path)
    MaxUnresp,       \* at most this many failed links
    MaxRestarts,     \* at most this many crashes
    MaxClockBack,    \* at most this many times Dest's clock goes backwards
    MaxPR,           \* at most this many path requests by applications
    MaxRateBlocks,   \* at most this many times a node starts rate-blocking Dest
    MaxHolds,        \* at most this many announces held by ingress control
    MaxHops,         \* state constraint only: hop counts beyond this are not explored
    DistinctSeconds, \* TRUE: Dest never emits two announces in the same second
    Features,        \* see above
    Fixes,           \* proposed changes to switch on; {} is the reference behaviour:
                     \*   "pass-on-after-pr"   F1/F2: a broadcast copy of an announce known
                     \*                        only from a path response is passed on
                     \*   "feasible-unresp"    F3: an unresponsive path takes the same
                     \*                        announce only from a strictly closer neighbour
                     \*   "same-announce"      F4: only a copy of the same announce ends a
                     \*                        pending rebroadcast
                     \*   "leaf-no-answer"     F7: only transport nodes answer requests that
                     \*                        waited for an announce
    Mutant,          \* a deliberate bug, to test that the properties catch it; "none"
    TrackTx,         \* count announce transmissions (tx), for NoStorm; FALSE keeps the
                     \* state space small (tx stays 0)
    None             \* model value: "no entry"

ASSUME Dest \in Nodes /\ TransportNodes \subseteq Nodes /\ Shared \subseteq Media
ASSUME Capped \subseteq Media

PATHFINDER_R           == 1   \* :167 retransmit retries
LOCAL_REBROADCASTS_MAX == 2   \* :175

\* Interface mode of n's interface on m (Interface.py:44-55).
IfMode(n, m) == IF \E t \in Modes : t[1] = n /\ t[2] = m
                THEN (CHOOSE t \in Modes : t[1] = n /\ t[2] = m)[3]
                ELSE "full"

VARIABLES
    clock,       \* Dest's clock (int(time.time()) in Destination.announce, Destination.py:333)
    nextId,      \* id of the next announce Dest emits (stands for its random blob)
    latestBcast, \* emission time of Dest's newest broadcast (non path-response) announce, 0 = none
    path,        \* [Nodes -> path table entry | None]                       :2815
    at,          \* [Nodes -> announce table entry | None]                   :2735
    held,        \* [Nodes -> held announce table entry | None]             :4078
    prPending,   \* [Nodes -> BOOLEAN]: Transport.path_requests has Dest     :3959
    prSeen,      \* [Nodes -> SUBSET ids]: path request tags already handled :2191
    inflight,    \* [Nodes -> BOOLEAN]: inflight_path_requests has Dest       :2243
    discWait,    \* [Nodes -> SUBSET Media]: requesting interfaces in
                 \* discovery_path_requests, waiting for an announce   :2246-2257, :4131
    engaged,     \* [Nodes -> BOOLEAN]: that entry's "engaged" (a search was sent)
    rateBlocked, \* [Nodes -> BOOLEAN]: the announce rate table blocks Dest   :2703
    saved,       \* [Nodes -> path table entry | None]: last saved path table
    capq,        \* [Nodes -> [Media -> announce | None]]: announce_queue (:1834)
    ingq,        \* [Nodes -> [Media -> announce | None]]: held_announces (Interface.py:297)
    chan,        \* [Links -> Seq(packet)]: packets in flight, in order per sender, medium, receiver
    losses, expiries, unresps, restarts, clockBacks, prs, rateBlocks, holds,  \* budgets used
    foreignCancel, \* history: a pending rebroadcast was cancelled by hearing a different announce
    fresh,       \* history: Dest announced after the last fault, with no node rate-blocking
    tx           \* history: [Nodes -> announces sent from the announce table or as answers]

vars == <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight, discWait,
          engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps, restarts,
          clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

-----------------------------------------------------------------------------
(* Packets *)

\* An announce: id = its random blob, em = emission time inside the blob,
\* hops as on the wire, tid = transport id in the header (None for HEADER_1),
\* ctx = "pr" for context PATH_RESPONSE.
Ann(id, em, hops, tid, ctx) ==
    [kind |-> "ann", id |-> id, em |-> em, hops |-> hops, tid |-> tid, ctx |-> ctx]

\* A path request for Dest: a tag and the sender's transport identity
\* (always included since 1.6.0, :3922).
PR(tag, tid) == [kind |-> "pr", id |-> tag, tid |-> tid]

MediaOf(n) == {m \in Media : n \in Attach[m]}

\* One FIFO channel per sender, medium and receiver: an instance's own packets
\* arrive in the order it sent them; different senders interleave freely.
Links == {l \in UNION {{<<s, m, r>> : s \in Attach[m], r \in Attach[m]} : m \in Media} : l[1] # l[3]}

\* Transport.transmit on each medium in ms: every other instance on it hears it.
Send(c, n, ms, pkt) ==
    [l \in Links |-> IF l[1] = n /\ l[2] \in ms THEN Append(c[l], pkt) ELSE c[l]]

Remove(c, l, k) == [c EXCEPT ![l] = SubSeq(@, 1, k - 1) \o SubSeq(@, k + 1, Len(@))]

Pop(c, l) == Remove(c, l, 1)

Bump(t, n, b) == IF b /\ TrackTx THEN [t EXCEPT ![n] = @ + 1] ELSE t

NoQueue == [m \in Media |-> None]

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
    /\ inflight = [n \in Nodes |-> FALSE]
    /\ discWait = [n \in Nodes |-> {}]
    /\ engaged = [n \in Nodes |-> FALSE]
    /\ rateBlocked = [n \in Nodes |-> FALSE]
    /\ saved = [n \in Nodes |-> None]
    /\ capq = [n \in Nodes |-> NoQueue]
    /\ ingq = [n \in Nodes |-> NoQueue]
    /\ chan = [l \in Links |-> <<>>]
    /\ losses = 0 /\ expiries = 0 /\ unresps = 0 /\ restarts = 0 /\ clockBacks = 0 /\ prs = 0
    /\ rateBlocks = 0 /\ holds = 0
    /\ foreignCancel = FALSE
    /\ fresh = FALSE
    /\ tx = [n \in Nodes |-> 0]

-----------------------------------------------------------------------------
(* Dest *)

\* Destination.announce(): a new random blob stamped with the current second,
\* sent on every interface with hops 0 and no transport header. An
\* access-point interface sends no broadcast announces at all (:1778).
DestAnnounce ==
    /\ nextId <= MaxIds
    /\ chan' = Send(chan, Dest, {m \in MediaOf(Dest) : IfMode(Dest, m) # "ap"},
                    Ann(nextId, clock, 0, None, "none"))
    /\ tx' = Bump(tx, Dest, TRUE)
    /\ nextId' = nextId + 1
    /\ latestBcast' = clock
    /\ clock' = IF DistinctSeconds THEN clock + 1 ELSE clock
    /\ fresh' = \A n \in Nodes : ~rateBlocked[n]
    /\ UNCHANGED <<path, at, held, prPending, prSeen, inflight, discWait, engaged, rateBlocked,
                   saved, capq, ingq, losses, expiries, unresps, restarts, clockBacks, prs,
                   rateBlocks, holds, foreignCancel>>

Tick ==
    /\ clock < MaxClock
    /\ clock' = clock + 1
    /\ UNCHANGED <<nextId, latestBcast, path, at, held, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* A device without a real-time clock restarts, or NTP steps the clock back.
ClockBack ==
    /\ clockBacks < MaxClockBack
    /\ \E c \in 1..(clock - 1) : clock' = c
    /\ clockBacks' = clockBacks + 1
    /\ fresh' = FALSE
    /\ UNCHANGED <<nextId, latestBcast, path, at, held, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, prs, rateBlocks, holds, foreignCancel, tx>>

-----------------------------------------------------------------------------
(* Receiving an announce at instance n (preprocess_inbound, then _inbound) *)

\* Early prefilter, :2131-2144 with announce_prefilter :4463-4480.
\* Gravity is equal on all interfaces here, so the gravity clause never fires.
Prefiltered(n, p) ==
    /\ path[n] # None
    /\ p.ctx # "pr"
    /\ ~prPending[n]
    /\ discWait[n] = {}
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
          seen == p.id \in BlobIds(pe.blobs) /\ Mutant # "seen-is-new"
      IN
      \* proposed F1/F2: known only from a path response, now heard as a broadcast
      IF "pass-on-after-pr" \in Fixes /\ pe.pkt.ctx = "pr" /\ p.ctx = "none" /\ p.em >= tb
      THEN [add |-> TRUE, ins |-> FALSE]
      ELSE IF h <= pe.hops
      THEN IF ~seen /\ (p.em > tb \/ Mutant = "accept-older") THEN [add |-> TRUE, ins |-> FALSE]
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

\* received_from, :2593: the transport id, or the destination itself.
NextHop(p) == IF p.tid = None \/ Mutant = "wrong-next-hop" THEN Dest ELSE p.tid

PktOf(p) == [id |-> p.id, em |-> p.em, ctx |-> p.ctx]

\* Ingress control (:2155-2166, Interface.py:297-306) may hold an announce for
\* a destination not in the path table, unless a request for it is waiting.
CanHold(n) ==
    /\ "ingress" \in Features
    /\ holds < MaxHolds
    /\ path[n] = None /\ ~prPending[n] /\ discWait[n] = {}

\* Instance n processes announce p heard on m; c is the channel state without
\* it and q the ingress queues without it. mayHold: ingress control may hold it.
HandleAnn(n, m, p, c, q, mayHold) ==
    LET h == p.hops + (IF Mutant = "no-hop-increment" THEN 0 ELSE 1)    \* :2114
        skip == n = Dest \/ Prefiltered(n, p)
    IN
    \/ /\ skip
       /\ chan' = c
       /\ ingq' = q
       /\ UNCHANGED <<path, at, inflight, discWait, engaged, rateBlocked, rateBlocks, holds,
                      foreignCancel, fresh, tx>>
    \/ /\ ~skip /\ mayHold /\ CanHold(n)
       /\ chan' = c
       /\ ingq' = [q EXCEPT ![n][m] = p]          \* a later copy replaces the held one
       /\ holds' = holds + 1
       /\ UNCHANGED <<path, at, inflight, discWait, engaged, rateBlocked, rateBlocks,
                      foreignCancel, fresh, tx>>
    \/ /\ ~skip
       /\ ingq' = q
       /\ UNCHANGED holds
       /\ \E early \in BOOLEAN, newBlock \in BOOLEAN :
         LET at1 == AfterHeard(n, p, h, early)
             d   == Decide(n, p, h)
             pe  == path[n]
             blobs == IF pe = None THEN <<[id |-> p.id, em |-> p.em]>>
                      ELSE IF p.id \in BlobIds(pe.blobs) THEN pe.blobs
                      ELSE Append(pe.blobs, [id |-> p.id, em |-> p.em])
             \* :2702-2708 the rate limit applies to accepted announces other
             \* than path responses, on interfaces with a rate target (on by
             \* default where transport is enabled, Reticulum.py:1173)
             limited == "ratelimit" \in Features /\ n \in TransportNodes /\ p.ctx # "pr" /\ d.add
             blocked == limited /\ (rateBlocked[n] \/ newBlock)
         IN
         /\ newBlock => (limited /\ ~rateBlocked[n] /\ rateBlocks < MaxRateBlocks)
         /\ rateBlocked' = [rateBlocked EXCEPT ![n] = @ \/ newBlock]
         /\ rateBlocks' = IF newBlock THEN rateBlocks + 1 ELSE rateBlocks
         /\ fresh' = (fresh /\ ~newBlock)
         /\ foreignCancel' = (foreignCancel \/
                (at[n] # None /\ Removes(n, p, h, early) /\ at[n].ann.id # p.id))
         /\ IF d.add
            THEN
              \* :2879 the announce resolves an in-flight request; :2812-2836
              \* requests that waited for it are answered at once, on the
              \* interfaces they came from, by any instance (transport or not)
              /\ inflight' = [inflight EXCEPT ![n] = FALSE]
              /\ discWait' = [discWait EXCEPT ![n] = {}]
              /\ engaged' = [engaged EXCEPT ![n] = FALSE]
              /\ LET ans == IF "leaf-no-answer" \in Fixes /\ n \notin TransportNodes
                            THEN {} ELSE discWait[n]
                 IN  /\ chan' = Send(c, n, ans, Ann(p.id, p.em, h, n, "pr"))
                     /\ tx' = Bump(tx, n, ans # {})
              /\ path' =
                   IF ~blocked
                   THEN [path EXCEPT ![n] =
                           [nh |-> NextHop(p), hops |-> h, blobs |-> blobs, pkt |-> PktOf(p),
                            med |-> m, expired |-> FALSE, unresp |-> FALSE]]
                   \* :2839-2849 rate-blocked: an existing entry takes the new
                   \* next hop, hops and blobs, but keeps its expiry; none is created
                   ELSE IF pe = None THEN path
                   ELSE [path EXCEPT ![n] =
                           [pe EXCEPT !.nh = NextHop(p), !.hops = h, !.blobs = blobs,
                                      !.pkt = PktOf(p), !.med = m, !.unresp = FALSE]]
              \* :2722-2748 a transport node re-broadcasts what it accepted,
              \* path responses and rate-blocked announces excepted
              /\ at' = [at EXCEPT ![n] =
                    IF n \in TransportNodes /\ ~d.ins /\ ~blocked
                       /\ (p.ctx # "pr" \/ Mutant = "rebroadcast-pr")
                    THEN NewATEntry(p, h) ELSE at1]
            ELSE
              /\ chan' = c
              /\ UNCHANGED <<inflight, discWait, engaged, path, tx>>
              \* :2692-2696: remember non-shared interfaces that already have it
              /\ at' = [at EXCEPT ![n] =
                    IF at1 # None /\ at1.ann.id = p.id /\ at1.ann.ctx = p.ctx /\ m \notin Shared
                    THEN [at1 EXCEPT !.dedup = @ \cup {m}] ELSE at1]

\* Positions in channel l of announces that may be taken next: the first
\* packet, or with the inbound priority queue an announce that has only path
\* requests before it.
AnnIndex(l) ==
    {k \in 1..Len(chan[l]) :
        /\ chan[l][k].kind = "ann"
        /\ (k = 1 \/ "priority" \in Features)
        /\ \A j \in 1..(k - 1) : chan[l][j].kind = "pr"}

RecvAnn(l) ==
    \E k \in AnnIndex(l) :
        /\ HandleAnn(l[3], l[2], chan[l][k], Remove(chan, l, k), ingq, TRUE)
        /\ UNCHANGED <<clock, nextId, latestBcast, held, prPending, prSeen, saved, capq,
                       losses, expiries, unresps, restarts, clockBacks, prs>>

\* Interface.py:308-341: a held announce is let in later and processed then.
IngressRelease(n, m) ==
    /\ ingq[n][m] # None
    /\ HandleAnn(n, m, ingq[n][m], chan, [ingq EXCEPT ![n][m] = None], FALSE)
    /\ UNCHANGED <<clock, nextId, latestBcast, held, prPending, prSeen, saved, capq,
                   losses, expiries, unresps, restarts, clockBacks, prs>>

-----------------------------------------------------------------------------
(* Receiving a path request at instance n (inbound :2170-2259, path_request :3986) *)

\* Interfaces a recursive search goes out on (:4152-4163): all others; from a
\* boundary interface only boundary and gateway ones (:3997). Not where
\* announces are queued (:3943).
SearchTo(n, m) ==
    {x \in MediaOf(n) \ {m} :
        /\ IfMode(n, m) # "boundary" \/ IfMode(n, x) \in {"boundary", "gateway"}
        /\ capq[n][x] = None}

\* :3950 on a slow interface the announce cap may also stop a search.
CapSkippable(s) == IF "capqueue" \in Features THEN s \cap Capped ELSE {}

RecvPR(l) ==
    LET n == l[3]
        m == l[2]
        r == Head(chan[l])
        new == r.id \notin prSeen[n] \/ Mutant = "no-tag-dedup"          \* :2191 tag dedup
        \* :2236-2257 a request for Dest is already in flight here: this one
        \* only waits for an announce, it is not answered from the table
        batch == new /\ inflight[n]
        process == new /\ ~inflight[n]
        \* :4020-4023 the local destination answers with a fresh announce on
        \* the requesting interface only
        destAnswers == process /\ n = Dest /\ nextId <= MaxIds
        \* :4025 a transport instance that knows a path counts as answering
        \* (:4181), even where a check below stops the answer
        known == process /\ n # Dest /\ n \in TransportNodes /\ path[n] # None
        answer == /\ known
                  /\ ~(IfMode(n, m) = "roaming" /\ m = path[n].med)                 \* :4034
                  /\ (r.tid # path[n].nh \/ Mutant = "no-requestor-check")           \* :4040
        \* :3992-3999, :4097-4163 a transport instance without a path searches
        \* on behalf of requests from ap, gateway, roaming and boundary
        \* interfaces: it sends the request on (same tag) and waits
        search == /\ process /\ n # Dest /\ n \in TransportNodes /\ path[n] = None
                  /\ IfMode(n, m) \in {"ap", "gateway", "roaming", "boundary"}
                  /\ ~(discWait[n] # {} /\ engaged[n])
    IN
    /\ chan[l] # <<>>
    /\ r.kind = "pr"
    /\ \E skip \in (IF search THEN SUBSET CapSkippable(SearchTo(n, m)) ELSE {{}}) :
         LET fwd == SearchTo(n, m) \ skip IN
         /\ chan' = CASE destAnswers -> Send(Pop(chan, l), Dest, {m}, Ann(nextId, clock, 0, None, "pr"))
                      [] search      -> Send(Pop(chan, l), n, fwd, PR(r.id, n))
                      [] OTHER       -> Pop(chan, l)
         /\ prPending' = IF search /\ fwd # {} THEN [prPending EXCEPT ![n] = TRUE] ELSE prPending
    /\ tx' = Bump(tx, Dest, destAnswers)
    /\ prSeen' = IF new THEN [prSeen EXCEPT ![n] = @ \cup {r.id}] ELSE prSeen
    /\ inflight' = IF process THEN [inflight EXCEPT ![n] = ~(destAnswers \/ known)] ELSE inflight
    /\ discWait' = IF batch \/ search THEN [discWait EXCEPT ![n] = @ \cup {m}] ELSE discWait
    /\ engaged' = CASE search                      -> [engaged EXCEPT ![n] = TRUE]
                    [] batch /\ discWait[n] = {}   -> [engaged EXCEPT ![n] = FALSE]
                    [] OTHER                       -> engaged
    /\ CASE destAnswers ->
              /\ nextId' = nextId + 1
              /\ UNCHANGED <<at, held>>
         [] answer ->
              \* :4044-4085 answer from the path table with the cached announce,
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
    /\ UNCHANGED <<latestBcast, path, rateBlocked, saved, capq, ingq, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh>>

-----------------------------------------------------------------------------
(* Announce table job, :965-1030, and outbound, :1760-1877 *)

\* :1770-1812 may a broadcast (non-attached) announce from n go out on x?
\* It depends on the mode of x and of the interface the path came in on.
BroadcastAllowed(n, x) ==
    LET from == IfMode(n, path[n].med) IN
    CASE IfMode(n, x) = "ap"       -> FALSE
      [] IfMode(n, x) = "roaming"  -> from \notin {"roaming", "boundary"}
      [] IfMode(n, x) = "boundary" -> from # "roaming"
      [] OTHER                     -> TRUE

\* :1814-1835 interfaces where the announce cap may queue a rebroadcast
CapMedia(n, ms) ==
    IF "capqueue" \in Features
    THEN {x \in ms : x \in Capped /\ IfMode(n, x) \in {"full", "gateway"}}
    ELSE {}

\* One destination: one queued announce per interface at most. A newer
\* emission replaces it, an older or equal one is dropped (:1838-1852).
Enqueue(old, pkt) == IF old = None \/ pkt.em > old.em THEN pkt ELSE old

RetryLimit == IF Mutant = "more-retries" THEN 3 ELSE 2

Rebroadcast(n) ==
    LET e == at[n]
        pkt == Ann(e.ann.id, e.ann.em, e.hops, n, IF e.block THEN "pr" ELSE "none")
        \* with an attached interface only that one; otherwise every interface
        \* not in the dedup set that the modes allow, and nothing at all if
        \* the path has gone meanwhile
        ms  == IF e.attached # None THEN {e.attached}
               ELSE IF path[n] = None THEN {}
               ELSE {x \in MediaOf(n) \ e.dedup : BroadcastAllowed(n, x)}
        cm  == IF e.attached # None THEN {} ELSE CapMedia(n, ms)
    IN
    /\ e # None
    /\ e.retries < RetryLimit
    \* q: interfaces where the cap holds it back (always where one is queued)
    /\ \E q \in SUBSET cm :
         /\ \A x \in cm : capq[n][x] # None => x \in q
         /\ chan' = Send(chan, n, ms \ q, pkt)
         /\ capq' = [capq EXCEPT ![n] = [x \in Media |-> IF x \in q THEN Enqueue(@[x], pkt) ELSE @[x]]]
    /\ tx' = Bump(tx, n, TRUE)
    /\ at' = [at EXCEPT ![n] = IF held[n] # None /\ Mutant # "drop-held" THEN held[n]
                               ELSE [e EXCEPT !.retries = @ + 1]]
    /\ held' = [held EXCEPT ![n] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, ingq, losses, expiries, unresps, restarts,
                   clockBacks, prs, rateBlocks, holds, foreignCancel, fresh>>

Complete(n) ==
    /\ at[n] # None
    /\ at[n].retries >= RetryLimit
    /\ at' = [at EXCEPT ![n] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, held, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* Interface.py:456-491: the queued announce goes out when the cap allows.
CapRelease(n, x) ==
    /\ capq[n][x] # None
    /\ chan' = Send(chan, n, {x}, capq[n][x])
    /\ capq' = [capq EXCEPT ![n][x] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight,
                   discWait, engaged, rateBlocked, saved, ingq, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

-----------------------------------------------------------------------------
(* Path table maintenance and the environment *)

\* The entry times out (PATH_TIMEOUT, never-used linger) or expire_path() is
\* called (:3822); it stays in the table until the next cull.
Expire(n) ==
    /\ expiries < MaxExpire
    /\ path[n] # None /\ ~path[n].expired
    /\ path' = [path EXCEPT ![n].expired = TRUE]
    /\ expiries' = expiries + 1
    /\ fresh' = FALSE
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, unresps, restarts,
                   clockBacks, prs, rateBlocks, holds, foreignCancel, tx>>

Cull(n) ==                                                 \* :1205
    /\ path[n] # None /\ path[n].expired
    /\ path' = [path EXCEPT ![n] = None]
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* :1103-1170 a link request that transport node n forwarded (it came in on
\* b) was never proved. With a path (when Dest or the initiator is one hop
\* away) n marks the path unresponsive, unless b is a boundary interface, and
\* asks again on every interface but b; without a path it asks everywhere.
\* The requests go out from handle_disovery_path_requests (:4274-4296).
LinkFailOn(n, b) ==
    LET to == IF path[n] = None THEN MediaOf(n) ELSE MediaOf(n) \ {b} IN
    /\ unresps < MaxUnresp
    /\ n \in TransportNodes /\ b \in MediaOf(n)
    /\ path' = IF path[n] = None \/ IfMode(n, b) = "boundary" THEN path
               ELSE [path EXCEPT ![n].unresp = TRUE]
    /\ chan' = Send(chan, n, to, PR(prs + 1, n))
    /\ prPending' = IF to # {} THEN [prPending EXCEPT ![n] = TRUE] ELSE prPending
    /\ prs' = IF to # {} THEN prs + 1 ELSE prs      \* a tag is only made for a request sent
    /\ unresps' = unresps + 1
    /\ fresh' = FALSE
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prSeen, inflight, discWait, engaged,
                   rateBlocked, saved, capq, ingq, losses, expiries, restarts, clockBacks,
                   rateBlocks, holds, foreignCancel, tx>>

LinkFail(n) == \E b \in MediaOf(n) : LinkFailOn(n, b)

\* Transport nodes save the path table every 12 h and at a clean exit.
Persist(n) ==
    /\ "restore" \in Features /\ n \in TransportNodes
    /\ saved[n] # path[n]
    /\ saved' = [saved EXCEPT ![n] = path[n]]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight,
                   discWait, engaged, rateBlocked, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* Power loss or crash: everything in memory is gone (path request tags too:
\* discovery_pr_tags is never saved). A transport node loads its last saved
\* path table (:556-620); path states are not saved.
Restart(n) ==
    /\ restarts < MaxRestarts
    /\ n # Dest
    /\ path' = [path EXCEPT ![n] =
                  IF "restore" \in Features /\ n \in TransportNodes /\ saved[n] # None
                  THEN [saved[n] EXCEPT !.unresp = FALSE] ELSE None]
    /\ at' = [at EXCEPT ![n] = None]
    /\ held' = [held EXCEPT ![n] = None]
    /\ prPending' = [prPending EXCEPT ![n] = FALSE]
    /\ prSeen' = [prSeen EXCEPT ![n] = {}]
    /\ inflight' = [inflight EXCEPT ![n] = FALSE]
    /\ discWait' = [discWait EXCEPT ![n] = {}]
    /\ engaged' = [engaged EXCEPT ![n] = FALSE]
    /\ rateBlocked' = [rateBlocked EXCEPT ![n] = FALSE]
    /\ capq' = [capq EXCEPT ![n] = NoQueue]
    /\ ingq' = [ingq EXCEPT ![n] = NoQueue]
    /\ restarts' = restarts + 1
    /\ fresh' = FALSE
    /\ UNCHANGED <<clock, nextId, latestBcast, saved, chan, losses, expiries, unresps,
                   clockBacks, prs, rateBlocks, holds, foreignCancel, tx>>

\* An application calls request_path (:3905): one-hop broadcast on every interface.
RequestPath(n) ==
    /\ prs < MaxPR
    /\ n # Dest
    /\ chan' = Send(chan, n, MediaOf(n), PR(prs + 1, n))
    /\ prPending' = [prPending EXCEPT ![n] = TRUE]
    /\ prs' = prs + 1
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, losses, expiries, unresps, restarts,
                   clockBacks, rateBlocks, holds, foreignCancel, fresh, tx>>

PRTimeout(n) ==                                            \* :1239 gate timeout
    /\ prPending[n]
    /\ prPending' = [prPending EXCEPT ![n] = FALSE]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* :1247-1252 an in-flight request is forgotten after the gate timeout.
InflightTimeout(n) ==
    /\ inflight[n]
    /\ inflight' = [inflight EXCEPT ![n] = FALSE]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* :1259-1266 requests waiting for an announce time out.
DiscTimeout(n) ==
    /\ discWait[n] # {}
    /\ discWait' = [discWait EXCEPT ![n] = {}]
    /\ engaged' = [engaged EXCEPT ![n] = FALSE]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight,
                   rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps, restarts,
                   clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* Storage.py check_and_update: the block ends once enough time has passed.
RateUnblock(n) ==
    /\ rateBlocked[n]
    /\ rateBlocked' = [rateBlocked EXCEPT ![n] = FALSE]
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight,
                   discWait, engaged, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* Following next hops from n through transport nodes reaches Dest after k
\* hops (0: it does not).
RECURSIVE ChainLen(_, _)
ChainLen(n, k) ==
    IF k > Cardinality(Nodes) \/ path[n] = None THEN 0
    ELSE IF path[n].nh = Dest THEN k
    ELSE IF path[n].nh \notin TransportNodes THEN 0
    ELSE ChainLen(path[n].nh, k + 1)

\* :3011-3034 a transport node relays a link proof that came back over more
\* or fewer hops than its path says: the path takes the proof's hop count
\* and is marked responsive.
Rebalance(n) ==
    LET k == ChainLen(n, 1) IN
    /\ "rebalance" \in Features /\ n \in TransportNodes
    /\ k > 0 /\ k # path[n].hops
    /\ path' = [path EXCEPT ![n].hops = k, ![n].unresp = FALSE]
    /\ UNCHANGED <<clock, nextId, latestBcast, at, held, prPending, prSeen, inflight, discWait,
                   engaged, rateBlocked, saved, capq, ingq, chan, losses, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, fresh, tx>>

\* Any packet in flight may be lost (collision, noise, a dropped TCP connection).
LoseAt(l, i) ==
    /\ losses < MaxLoss
    /\ i \in 1..Len(chan[l])
    /\ chan' = Remove(chan, l, i)
    /\ losses' = losses + 1
    /\ fresh' = FALSE
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight,
                   discWait, engaged, rateBlocked, saved, capq, ingq, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, tx>>

Lose(l) == \E i \in 1..Len(chan[l]) : LoseAt(l, i)

\* Interface.py:463-469 a queued announce goes stale (counted as a loss).
CapStale(n, x) ==
    /\ losses < MaxLoss
    /\ capq[n][x] # None
    /\ capq' = [capq EXCEPT ![n][x] = None]
    /\ losses' = losses + 1
    /\ fresh' = FALSE
    /\ UNCHANGED <<clock, nextId, latestBcast, path, at, held, prPending, prSeen, inflight,
                   discWait, engaged, rateBlocked, saved, ingq, chan, expiries, unresps,
                   restarts, clockBacks, prs, rateBlocks, holds, foreignCancel, tx>>

-----------------------------------------------------------------------------

Next ==
    \/ DestAnnounce \/ Tick \/ ClockBack
    \/ \E l \in Links : RecvAnn(l) \/ RecvPR(l) \/ Lose(l)
    \/ \E n \in Nodes :
         \/ Rebroadcast(n) \/ Complete(n)
         \/ Expire(n) \/ Cull(n) \/ LinkFail(n) \/ Persist(n) \/ Restart(n)
         \/ RequestPath(n) \/ PRTimeout(n) \/ InflightTimeout(n) \/ DiscTimeout(n)
         \/ RateUnblock(n) \/ Rebalance(n)
         \/ \E x \in MediaOf(n) : CapRelease(n, x) \/ CapStale(n, x) \/ IngressRelease(n, x)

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

\* A loop closed by a path response: the "next hop is the requestor" check
\* (:4040) was meant to keep path responses from pointing back.
NoLoopFromPathResponse ==
    \A n \in Nodes : ~(OnLoop(n) /\ path[n].pkt.ctx = "pr")

\* Only Dest and transport nodes forward (:2375): a next hop anywhere else
\* is a black hole.
NextHopForwards ==
    \A n \in Nodes : path[n] # None => path[n].nh \in TransportNodes \cup {Dest}

\* The next hop is on the interface the path came in on.
NextHopAdjacent ==
    \A n \in Nodes : path[n] # None => path[n].nh \in Attach[path[n].med]

\* Instances within k hops of Dest, through instances that pass announces on.
RECURSIVE Within(_)
Within(k) ==
    IF k = 0 THEN {Dest}
    ELSE LET w == Within(k - 1)
             relays == {x \in w : x = Dest \/ x \in TransportNodes}
         IN  w \cup UNION {Attach[m] : m \in UNION {MediaOf(x) : x \in relays}}

Reachable == Within(Cardinality(Nodes)) \ {Dest}

Dist(n) == CHOOSE k \in 1..Cardinality(Nodes) : n \in Within(k) /\ n \notin Within(k - 1)

\* No path claims fewer hops than the network has.
HopsAtLeastDistance ==
    \A n \in Reachable : path[n] # None => path[n].hops >= Dist(n)

Quiet ==
    /\ \A l \in Links : chan[l] = <<>>
    /\ \A n \in Nodes : at[n] = None /\ held[n] = None
    /\ \A n \in Nodes : \A x \in Media : capq[n][x] = None /\ ingq[n][x] = None

Undisturbed ==
    losses = 0 /\ expiries = 0 /\ unresps = 0 /\ restarts = 0 /\ clockBacks = 0 /\ rateBlocks = 0

Knows(n) == path[n] # None /\ Timebase(path[n].blobs) >= latestBcast

\* With nothing lost, expired, restarted or blocked, once the network is quiet
\* every reachable instance knows Dest's newest broadcast announce (or a newer one).
ConvergedWhenQuiet ==
    (Quiet /\ Undisturbed /\ latestBcast > 0) => \A n \in Reachable : Knows(n)

\* Whatever happened before, one announce from Dest after the last fault
\* repairs everything once the network is quiet: no loops, and every
\* reachable instance knows it.
RepairedByNextAnnounce ==
    (Quiet /\ fresh) => (NoLoop /\ \A n \in Reachable : Knows(n))

\* A pending rebroadcast is only ended by hearing a copy of the same announce.
NoForeignCancel == ~foreignCancel

\* Announce transmissions stay within what the protocol intends: each
\* announce sent at most twice per instance (first send and one retry), one
\* answer per path request, and again after each fault that makes an instance
\* forget what it has seen.
NoStorm ==
    \A n \in Nodes :
        tx[n] <= (2 * (nextId - 1) + prs) * (1 + restarts + expiries + unresps)

TypeOK ==
    /\ \A n \in Nodes : path[n] = None \/ (path[n].nh \in Nodes /\ path[n].med \in MediaOf(n))
    /\ \A n \in Nodes : discWait[n] \subseteq MediaOf(n)
    /\ \A n \in Nodes : at[n] = None \/ at[n].retries \in 0..RetryLimit

\* Search bound, not a property of the protocol.
HopBound ==
    /\ \A n \in Nodes : path[n] = None \/ path[n].hops <= MaxHops
    /\ \A l \in Links : \A i \in 1..Len(chan[l]) :
         chan[l][i].kind # "ann" \/ chan[l][i].hops <= MaxHops

=============================================================================
