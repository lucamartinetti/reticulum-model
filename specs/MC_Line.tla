---------------------------- MODULE MC_Line ----------------------------
(* d --m1-- a --m2-- b --m3-- c, point-to-point links (TCP-like).
   a and b are transport nodes, c is a leaf. *)
EXTENDS Routing

MCNodes     == {"d", "a", "b", "c"}
MCTransport == {"a", "b"}
MCMedia     == {"m1", "m2", "m3"}
MCAttach    == ("m1" :> {"d", "a"}) @@ ("m2" :> {"a", "b"}) @@ ("m3" :> {"b", "c"})
MCShared    == {}
=============================================================================
