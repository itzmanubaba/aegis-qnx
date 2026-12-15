---------------------------- MODULE AegisSnapshot ----------------------------
(***************************************************************************)
(* Crash-safety of the shared-memory state snapshot (CONTRACT §4.9,       *)
(* findings L-03, FAILOVER1-02, FAILOVER1-03, RESMGR1-05).                 *)
(*                                                                         *)
(* Writers: W1 = the active controller, W2 = the standby that takes over   *)
(* after W1 is SIGKILLed.  Every individual store is one step, so a writer *)
(* can die between any two stores ("crash at any point of publish").  A   *)
(* SIGKILLed writer may still execute stores until it is reaped            *)
(* (asynchronous kill, FAILOVER1-02).  W2 may itself be killed later.      *)
(* The reader R is the promoting standby / resmgr status / audit path.     *)
(*                                                                         *)
(* TwoSlot = TRUE: the v2 design.  Two slots, each with its own generation *)
(*   counter (odd = being written); the writer fills the slot the index   *)
(*   does NOT point at, CASes the generation back to even, then flips the  *)
(*   index.  A new writer normalises an odd generation it inherits (+2).   *)
(*   Readers retry at most 3 times, then use their own lockstep copy.      *)
(* TwoSlot = FALSE: the v1 single-slot seqlock of shared/protocol.h        *)
(*   (plain increments, no normalisation): negative control.              *)
(* PublishAfterBind = FALSE: the new writer starts publishing while the    *)
(*   killed writer may still run (v1 shadow publishes before it owns the   *)
(*   port, FAILOVER1-02): negative control.                                *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS TwoSlot, PublishAfterBind, Pubs, MaxRetries

W == {1, 2}
Val(w, k) == (w - 1) * Pubs + k          \* the k-th value writer w publishes (1-based)
Even(n) == n % 2 = 0

VARIABLES
  gen, da, db, idx,          \* shared memory: per-slot generation and two data words, index
  wpc, wslot, wg, wk,        \* writer program counter, slot, generation it set, publish count
  killed, reaped, faults,
  rpc, ri, rg, ra, rb, fails, \* reader: pc, slot, generation, data words, failed attempts
  result                     \* last reader outcome: "none" | "accept" | "fallback" | "torn"

vars == <<gen, da, db, idx, wpc, wslot, wg, wk, killed, reaped, faults,
          rpc, ri, rg, ra, rb, fails, result>>

Slots == IF TwoSlot THEN {0, 1} ELSE {0}

Init ==
  /\ gen = [s \in {0, 1} |-> 0] /\ da = [s \in {0, 1} |-> 0] /\ db = [s \in {0, 1} |-> 0]
  /\ idx = 0
  /\ wpc = [w \in W |-> IF w = 1 THEN "idle" ELSE "off"]
  /\ wslot = [w \in W |-> 0] /\ wg = [w \in W |-> 0] /\ wk = [w \in W |-> 0]
  /\ killed = [w \in W |-> FALSE] /\ reaped = [w \in W |-> FALSE] /\ faults = 0
  /\ rpc = "idx" /\ ri = 0 /\ rg = 0 /\ ra = 0 /\ rb = 0 /\ fails = 0 /\ result = "none"

Running(w) == wpc[w] \notin {"off"} /\ ~reaped[w]

(******************************* writer ************************************)
WBegin(w) ==
  /\ Running(w) /\ wpc[w] = "idle" /\ wk[w] < Pubs
  /\ IF TwoSlot
       THEN LET s == 1 - idx
                g == IF Even(gen[s]) THEN gen[s] + 1 ELSE gen[s] + 2
            IN gen' = [gen EXCEPT ![s] = g] /\ wslot' = [wslot EXCEPT ![w] = s]
               /\ wg' = [wg EXCEPT ![w] = g]
       ELSE gen' = [gen EXCEPT ![0] = gen[0] + 1] /\ wslot' = [wslot EXCEPT ![w] = 0]
            /\ UNCHANGED wg
  /\ wk' = [wk EXCEPT ![w] = wk[w] + 1]
  /\ wpc' = [wpc EXCEPT ![w] = "a"]
  /\ UNCHANGED <<da, db, idx, killed, reaped, faults, rpc, ri, rg, ra, rb, fails, result>>

WA(w) ==
  /\ Running(w) /\ wpc[w] = "a"
  /\ da' = [da EXCEPT ![wslot[w]] = Val(w, wk[w])]
  /\ wpc' = [wpc EXCEPT ![w] = "b"]
  /\ UNCHANGED <<gen, db, idx, wslot, wg, wk, killed, reaped, faults, rpc, ri, rg, ra, rb, fails, result>>

WB(w) ==
  /\ Running(w) /\ wpc[w] = "b"
  /\ db' = [db EXCEPT ![wslot[w]] = Val(w, wk[w])]
  /\ wpc' = [wpc EXCEPT ![w] = "end"]
  /\ UNCHANGED <<gen, da, idx, wslot, wg, wk, killed, reaped, faults, rpc, ri, rg, ra, rb, fails, result>>

WEnd(w) ==
  /\ Running(w) /\ wpc[w] = "end"
  /\ LET s == wslot[w] IN
     IF TwoSlot
       THEN \* CAS generation odd -> even; if someone else touched the slot, abandon
            IF gen[s] = wg[w]
              THEN gen' = [gen EXCEPT ![s] = wg[w] + 1] /\ wpc' = [wpc EXCEPT ![w] = "flip"]
              ELSE UNCHANGED gen /\ wpc' = [wpc EXCEPT ![w] = "idle"]
       ELSE gen' = [gen EXCEPT ![0] = gen[0] + 1] /\ wpc' = [wpc EXCEPT ![w] = "idle"]
  /\ UNCHANGED <<da, db, idx, wslot, wg, wk, killed, reaped, faults, rpc, ri, rg, ra, rb, fails, result>>

WFlip(w) ==
  /\ Running(w) /\ wpc[w] = "flip"
  /\ idx' = wslot[w]
  /\ wpc' = [wpc EXCEPT ![w] = "idle"]
  /\ UNCHANGED <<gen, da, db, wslot, wg, wk, killed, reaped, faults, rpc, ri, rg, ra, rb, fails, result>>

\* The standby takes over once W1 is killed (and, in the v2 design, only after
\* the killed writer is gone: it publishes only after it owns the port).
Takeover ==
  /\ wpc[2] = "off" /\ killed[1]
  /\ PublishAfterBind => reaped[1]
  /\ wpc' = [wpc EXCEPT ![2] = "idle"]
  /\ UNCHANGED <<gen, da, db, idx, wslot, wg, wk, killed, reaped, faults, rpc, ri, rg, ra, rb, fails, result>>

(******************************* reader ************************************)
RIdx ==
  /\ rpc = "idx" /\ ri' = (IF TwoSlot THEN idx ELSE 0) /\ rpc' = "g1"
  /\ result' = "none"                      \* a new read attempt starts
  /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, killed, reaped, faults, rg, ra, rb, fails>>

Fail ==   \* one failed attempt; after MaxRetries use the reader's own lockstep copy
  IF fails + 1 >= MaxRetries
    THEN fails' = 0 /\ result' = "fallback"
    ELSE fails' = fails + 1 /\ UNCHANGED result

RG1 ==
  /\ rpc = "g1" /\ rg' = gen[ri]
  /\ IF Even(gen[ri]) THEN rpc' = "a" /\ UNCHANGED <<fails, result>>
                      ELSE rpc' = "idx" /\ Fail
  /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, killed, reaped, faults, ri, ra, rb>>

RA == /\ rpc = "a" /\ ra' = da[ri] /\ rpc' = "b"
      /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, killed, reaped, faults, ri, rg, rb, fails, result>>
RB == /\ rpc = "b" /\ rb' = db[ri] /\ rpc' = "g2"
      /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, killed, reaped, faults, ri, rg, ra, fails, result>>

RG2 ==
  /\ rpc = "g2" /\ rpc' = "idx"
  /\ IF gen[ri] = rg
       THEN fails' = 0 /\ result' = (IF ra = rb THEN "accept" ELSE "torn")
       ELSE Fail
  /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, killed, reaped, faults, ri, rg, ra, rb>>

(******************************* environment *******************************)
Kill(w) ==
  /\ faults < 2 /\ faults' = faults + 1
  /\ Running(w) /\ ~killed[w]
  /\ killed' = [killed EXCEPT ![w] = TRUE]
  /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, reaped, rpc, ri, rg, ra, rb, fails, result>>

Reap(w) ==
  /\ killed[w] /\ ~reaped[w] /\ reaped' = [reaped EXCEPT ![w] = TRUE]
  /\ UNCHANGED <<gen, da, db, idx, wpc, wslot, wg, wk, killed, faults, rpc, ri, rg, ra, rb, fails, result>>

Writer(w) == WBegin(w) \/ WA(w) \/ WB(w) \/ WEnd(w) \/ WFlip(w)
Reader == RIdx \/ RG1 \/ RA \/ RB \/ RG2

Next == (\E w \in W : Writer(w) \/ Kill(w) \/ Reap(w)) \/ Takeover \/ Reader

Spec == Init /\ [][Next]_vars
        /\ (\A w \in W : WF_vars(Writer(w)) /\ WF_vars(Reap(w)))
        /\ WF_vars(Takeover) /\ WF_vars(Reader)

(******************************* properties ********************************)
\* A reader never accepts a snapshot mixed from two publications.
NoTornAccept == result # "torn"

\* A dead (or killed-mid-publish) writer never blocks readers: the reader keeps
\* completing reads, from a slot or (after MaxRetries) from its own copy.
ReaderNeverBlocked == []<>(result \in {"accept", "fallback"})

\* Stronger: once every writer has stopped (dead or out of publications), the
\* reader gets a genuinely published snapshot from shared memory, not just its
\* fallback copy.
QuiescentReadSucceeds ==
  (<>[](\A w \in W : wpc[w] \in {"off", "idle"} \/ reaped[w])) => []<>(result = "accept")
=============================================================================
