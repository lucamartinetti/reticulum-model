---------------------------- MODULE MC_Lora ----------------------------
(* d --p1-- a, then a, b, c share one LoRa channel L. All but d are
   transport nodes; d is a destination behind a point-to-point link. *)
EXTENDS Routing

MCNodes     == {"d", "a", "b", "c"}
MCTransport == {"a", "b", "c"}
MCMedia     == {"p1", "L"}
MCAttach    == ("p1" :> {"d", "a"}) @@ ("L" :> {"a", "b", "c"})
MCShared    == {"L"}
=============================================================================
