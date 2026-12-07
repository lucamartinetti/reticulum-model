------------------------------ MODULE Trace ------------------------------
(***************************************************************************)
(* Trace validation: can the model take the steps a run of the real code   *)
(* took, through the same states?                                          *)
(*                                                                         *)
(* harness/fuzz.py writes the run as one JSON line per step: the step      *)
(* (deliver, lose, tick, announce, ...) and every instance's tables and    *)
(* every channel after it. The first line also names the interface modes, *)
(* the slow (capped) media and the optional mechanisms that are on. Each   *)
(* logged step is matched by the model action for it; a "tick" (jobs()    *)
(* after the clock moved on) by any number of that instance's timer        *)
(* actions. After each step the model state must equal the logged one.     *)
(* The run is accepted when every step matched (TLC then stops and prints  *)
(* ACCEPTED); otherwise TLC runs out of states and prints how far it got.  *)
(***************************************************************************)
EXTENDS Routing, Json, IOUtils

Log == ndJsonDeserialize(IOEnv.TRACE)

SetOf(s) == {s[k] : k \in DOMAIN s}

\* The network's settings, from the log's first line.
TraceModes    == {<<t[1], t[2], t[3]>> : t \in SetOf(Log[1].action.modes)}
TraceCapped   == SetOf(Log[1].action.capped)
TraceFeatures == SetOf(Log[1].action.features)

VARIABLES i, phase, sub
tvars == <<i, phase, sub>>

ASSUME TLCSet(1, 0)

-----------------------------------------------------------------------------
(* The model state in the log's terms *)

Str(x) == IF x = None THEN "" ELSE x

ObsPkt(p) ==
    IF p.kind = "ann"
    THEN [kind |-> "ann", id |-> p.id, em |-> p.em, hops |-> p.hops, tid |-> Str(p.tid), ctx |-> p.ctx]
    ELSE [kind |-> "pr", id |-> p.id, tid |-> p.tid]

ObsChan(s) == [k \in 1..Len(s) |-> ObsPkt(s[k])]

PathIs(n, o) ==
    IF ~o.has THEN path[n] = None
    ELSE /\ path[n] # None
         /\ path[n].nh = o.nh
         /\ path[n].hops = o.hops
         /\ [k \in 1..Len(path[n].blobs) |-> path[n].blobs[k].id] = o.blobs
         /\ path[n].pkt.id = o.pid
         /\ path[n].pkt.ctx = o.pctx
         /\ path[n].med = o.med
         /\ path[n].unresp = o.unresp
         /\ path[n].expired = o.expired

EntryIs(e, o) ==
    IF ~o.has THEN e = None
    ELSE /\ e # None
         /\ e.ann.id = o.id
         /\ e.ann.ctx = o.ctx
         /\ e.hops = o.hops
         /\ e.retries = o.retries
         /\ e.lclrb = o.lclrb
         /\ e.block = o.block
         /\ Str(e.attached) = o.attached
         /\ e.dedup = SetOf(o.dedup)

\* The announce queued on each of n's interfaces (none: not in the log's map).
CapqIs(n, o) ==
    \A x \in MediaOf(n) :
        IF x \in DOMAIN o THEN capq[n][x] # None /\ ObsPkt(capq[n][x]) = o[x]
        ELSE capq[n][x] = None

StateIs(o) ==
    /\ clock = o.clock
    /\ nextId = o.nextId
    /\ \A n \in Nodes :
         /\ PathIs(n, o.nodes[n].path)
         /\ EntryIs(at[n], o.nodes[n].at)
         /\ EntryIs(held[n], o.nodes[n].held)
         /\ prPending[n] = o.nodes[n].prp
         /\ prSeen[n] = SetOf(o.nodes[n].tags)
         /\ inflight[n] = o.nodes[n].inflight
         /\ discWait[n] = SetOf(o.nodes[n].disc)
         /\ engaged[n] = o.nodes[n].engaged
         /\ rateBlocked[n] = o.nodes[n].rblk
         /\ CapqIs(n, o.nodes[n].capq)
    /\ \A k \in DOMAIN o.chan :
         ObsChan(chan[<<o.chan[k].s, o.chan[k].m, o.chan[k].r>>]) = o.chan[k].pkts

-----------------------------------------------------------------------------
(* Steps *)

Ev == Log[i].action

\* The model action for a logged step. A tick has none of its own.
Primary ==
    CASE Ev.kind = "deliver"  -> RecvAnn(<<Ev.s, Ev.m, Ev.r>>) \/ RecvPR(<<Ev.s, Ev.m, Ev.r>>)
      [] Ev.kind = "lose"     -> LoseAt(<<Ev.s, Ev.m, Ev.r>>, Ev.i)
      [] Ev.kind = "announce" -> DestAnnounce
      [] Ev.kind = "clock"    -> Tick
      [] Ev.kind = "request"  -> RequestPath(Ev.n)
      [] Ev.kind = "crash"    -> Restart(Ev.n)
      [] Ev.kind = "linkfail" -> LinkFailOn(Ev.n, Ev.m)
      [] Ev.kind = "expire"   -> Expire(Ev.n)
      [] Ev.kind = "save"     -> IF saved[Ev.n] = path[Ev.n] THEN UNCHANGED vars ELSE Persist(Ev.n)
      [] Ev.kind = "release"  -> CapRelease(Ev.n, Ev.m)
      [] Ev.kind = "tick"     -> UNCHANGED vars

\* What Transport.jobs() may do at instance n. After a long wait (an hour)
\* paths may also have timed out: never-used ones linger for minutes only.
Timers(n) == Rebroadcast(n) \/ Complete(n) \/ Cull(n) \/ PRTimeout(n)
              \/ InflightTimeout(n) \/ DiscTimeout(n) \/ RateUnblock(n)
              \/ (Ev.kind = "tick" /\ "long" \in DOMAIN Ev /\ Ev.long /\ Expire(n))

TraceInit ==
    /\ Init
    /\ i = 1
    /\ phase = "check"
    /\ sub = 0

Act ==
    /\ phase = "act"
    /\ Primary
    /\ phase' = "check"
    /\ UNCHANGED <<i, sub>>

\* A tick runs the jobs; so does a failed link, whose request goes out
\* after the announce table has been served (jobs() looks at links after
\* it) and before the path table is culled.
Job ==
    /\ \/ phase = "check" /\ Ev.kind \in {"tick", "linkfail"}
       \/ phase = "act" /\ Ev.kind = "linkfail"
    /\ sub < 6
    /\ Timers(Ev.n)
    /\ sub' = sub + 1
    /\ UNCHANGED <<i, phase>>

Check ==
    /\ phase = "check"
    /\ StateIs(Log[i].state)
    /\ TLCSet(1, IF TLCGet(1) < i THEN i ELSE TLCGet(1))
    /\ IF i = Len(Log)
       THEN PrintT("ACCEPTED") /\ TLCSet("exit", TRUE)
       ELSE TRUE
    /\ i' = i + 1
    /\ phase' = "act"
    /\ sub' = 0
    /\ UNCHANGED vars

TraceNext == i <= Len(Log) /\ (Act \/ Job \/ Check)

TraceSpec == TraceInit /\ [][TraceNext]_<<vars, tvars>>

Report == PrintT(<<"matched steps", TLCGet(1), "of", Len(Log)>>)

=============================================================================
