---------------------------- MODULE AegisSession ----------------------------
(***************************************************************************)
(* Authenticated sessions and peer pinning on the QNX PLANT_STATE receive  *)
(* path, docs/mega/CONTRACT.md §3.3 (header: session_id random per sender  *)
(* start, seq strictly increasing per (sender, session)) and §3.9 ("first  *)
(* authenticated packet pins (session_id, src addr); a different session  *)
(* or address is accepted only after 500 ms with no valid packet from the *)
(* pinned one ... replay: seq <= last").                                   *)
(*                                                                         *)
(* Threat model (§2 hazard table "forged/corrupted traffic"):             *)
(*  - the MAC key k1 is secret: the attacker cannot create authentic      *)
(*    packets.  Forged packets fail the MAC and are not modelled further. *)
(*  - the MAC covers the header and payload but NOT the UDP source        *)
(*    address, so the attacker (address "atk") can capture any authentic *)
(*    packet ever sent and re-send it, from its own address, at any time. *)
(*    The network may also delay, reorder, duplicate and lose packets.    *)
(*  - plantd may restart (new random session_id, possibly a new source    *)
(*    port), and may fall silent (stall, restart) for longer than 500 ms. *)
(*  - the QNX receiver may restart (controller failover: the promoted      *)
(*    standby starts its own receive state).                              *)
(* Sessions are numbered 1, 2, ... in creation order.  That order is a    *)
(* GHOST: real session ids are random, so the receiver can only compare   *)
(* them if the design adds a MAC'd monotonic start stamp (knob Monotonic). *)
(*                                                                         *)
(* Knobs (TRUE = the hardening recommended in docs/mega/requests):        *)
(*   Pinning     pin (session, addr) at all (FALSE = accept any session)  *)
(*   ReplayCheck reject seq <= last within the pinned session             *)
(*   Monotonic   a new session must carry a newer MAC'd start stamp       *)
(*   AddrBound   the address may change only together with a new session *)
(*   InheritPin  a restarted receiver keeps (session, addr, last, stamp)  *)
(*               from the shared snapshot instead of pinning afresh       *)
(*   AddrValid   return-routability check before any (re)pin: QNX sends a *)
(*               MAC'd challenge to the candidate address; only plantd,   *)
(*               for its CURRENT session, can answer it (the attacker     *)
(*               receives the challenge but has no key).                  *)
(* One Tick = one silence quantum; Switch quanta stand for 500 ms.        *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS MaxSess, MaxSeq, Switch, MaxRxRestarts,
          Pinning, ReplayCheck, Monotonic, AddrBound, InheritPin, AddrValid

Srcs == {"p1", "p2"}                 \* plantd's possible source addresses
Addrs == Srcs \cup {"atk"}
Pkts == [sid : 1..MaxSess, seq : 1..MaxSeq, src : Srcs]
Cap(n, m) == IF n > m THEN m ELSE n

VARIABLES
  cur, curSrc, nseq,                 \* plantd: current session, its address, next seq
  sent,                              \* every authentic packet ever sent (capturable)
  pinSid, pinSrc, last, quiet,       \* receiver pin, last accepted seq, silence quanta
  rxRestarts, changes,
  pend,                              \* challenge outstanding: [sid, seq, from] or NoPend
  accepted, maxAccSid, lastEvent     \* ghosts

vars == <<cur, curSrc, nseq, sent, pinSid, pinSrc, last, quiet, rxRestarts, changes,
          pend, accepted, maxAccSid, lastEvent>>
NoPend == [sid |-> 0, seq |-> 0, from |-> "none"]

Init ==
  /\ cur = 1 /\ curSrc \in Srcs /\ nseq = 1 /\ sent = {}
  /\ pinSid = 0 /\ pinSrc = "none" /\ last = 0 /\ quiet = 0
  /\ rxRestarts = 0 /\ changes = 0 /\ pend = NoPend
  /\ accepted = {} /\ maxAccSid = 0 /\ lastEvent = "init"

TypeOK ==
  /\ cur \in 1..MaxSess /\ curSrc \in Srcs /\ nseq \in 1..MaxSeq + 1
  /\ sent \subseteq Pkts /\ pinSid \in 0..MaxSess /\ pinSrc \in Addrs \cup {"none"}
  /\ last \in 0..MaxSeq /\ quiet \in 0..Switch
  /\ pend \in [sid : 0..MaxSess, seq : 0..MaxSeq, from : Addrs \cup {"none"}]

\* ---------------------------- plantd ------------------------------------
Send ==
  /\ nseq <= MaxSeq
  /\ sent' = sent \cup {[sid |-> cur, seq |-> nseq, src |-> curSrc]}
  /\ nseq' = nseq + 1
  /\ lastEvent' = "send"
  /\ UNCHANGED <<cur, curSrc, pinSid, pinSrc, last, quiet, rxRestarts, changes, pend, accepted, maxAccSid>>

PlantRestart ==
  /\ cur < MaxSess
  /\ cur' = cur + 1 /\ nseq' = 1 /\ curSrc' \in Srcs
  /\ lastEvent' = "plant_restart"
  /\ UNCHANGED <<sent, pinSid, pinSrc, last, quiet, rxRestarts, changes, pend, accepted, maxAccSid>>

\* ---------------------------- receiver -----------------------------------
\* Packet p arrives from address `from` (its own source, or the attacker's).
Accept(p, from, isSwitch) ==
  /\ pend' = NoPend
  /\ pinSid' = p.sid /\ pinSrc' = from /\ last' = p.seq /\ quiet' = 0
  /\ changes' = IF isSwitch THEN changes + 1 ELSE changes
  /\ accepted' = accepted \cup {<<p.sid, p.seq>>}
  /\ maxAccSid' = IF p.sid > maxAccSid THEN p.sid ELSE maxAccSid
  /\ lastEvent' = IF <<p.sid, p.seq>> \in accepted THEN "dup_accept"
                  ELSE IF isSwitch THEN "switch" ELSE "accept"

Keep == UNCHANGED <<pinSid, pinSrc, last, quiet, changes, pend, accepted, maxAccSid, lastEvent>>

\* A (re)pin candidate: accepted at once, or (AddrValid) only after the challenge.
Candidate(p, from, isSwitch) ==
  IF AddrValid
  THEN /\ pend' = [sid |-> p.sid, seq |-> p.seq, from |-> from]
       /\ lastEvent' = "challenge"
       /\ UNCHANGED <<pinSid, pinSrc, last, quiet, changes, accepted, maxAccSid>>
  ELSE Accept(p, from, isSwitch)

Deliver(p, from) ==
  LET samePin  == p.sid = pinSid /\ from = pinSrc
      newSess  == p.sid # pinSid
      fresh    == ~ReplayCheck \/ p.seq > last \/ newSess
      stampOK  == ~Monotonic \/ ~newSess \/ p.sid > pinSid     \* ghost order = MAC'd stamp
      addrOK   == ~AddrBound \/ newSess \/ from = pinSrc
  IN
  /\ p \in sent /\ from \in {p.src, "atk"}
  /\ IF pinSid = 0 THEN Candidate(p, from, FALSE)
     ELSE IF ~Pinning THEN (IF fresh /\ stampOK THEN Accept(p, from, ~samePin) ELSE Keep)
     ELSE IF samePin THEN (IF fresh THEN Accept(p, from, FALSE) ELSE Keep)
     ELSE IF quiet >= Switch /\ fresh /\ stampOK /\ addrOK THEN Candidate(p, from, TRUE)
     ELSE Keep
  /\ UNCHANGED <<cur, curSrc, nseq, sent, rxRestarts>>

\* plantd answers a challenge only if it was sent to its own address and names its
\* current session; the answer (MAC'd, echoing the nonce) completes the pin.
Validate ==
  /\ AddrValid /\ pend # NoPend
  /\ pend.from = curSrc /\ pend.sid = cur
  /\ Accept([sid |-> pend.sid, seq |-> pend.seq, src |-> pend.from], pend.from, pinSid # 0)
  /\ UNCHANGED <<cur, curSrc, nseq, sent, rxRestarts>>

Tick ==
  /\ quiet' = Cap(quiet + 1, Switch)
  /\ lastEvent' = "tick"
  /\ UNCHANGED <<cur, curSrc, nseq, sent, pinSid, pinSrc, last, rxRestarts, changes, pend, accepted, maxAccSid>>

\* Controller failover: the receive state is either inherited or started afresh.
RxRestart ==
  /\ rxRestarts < MaxRxRestarts
  /\ rxRestarts' = rxRestarts + 1
  /\ IF InheritPin THEN UNCHANGED <<pinSid, pinSrc, last>>
     ELSE pinSid' = 0 /\ pinSrc' = "none" /\ last' = 0
  /\ quiet' = 0 /\ pend' = NoPend
  /\ lastEvent' = "rx_restart"
  /\ UNCHANGED <<cur, curSrc, nseq, sent, changes, accepted, maxAccSid>>

Next ==
  \/ Send \/ PlantRestart \/ Tick \/ RxRestart \/ Validate
  \/ \E p \in sent, from \in Addrs : Deliver(p, from)

Spec == Init /\ [][Next]_vars

(******************************* properties ********************************)
\* I10 (replay): no authentic packet is ever accepted twice.
NoReplayAccept == lastEvent # "dup_accept"

\* No rollback: once a session has been accepted, no older session's state is.
NoSessionRollback == pinSid = 0 \/ pinSid >= maxAccSid

\* Replies (SAFE_CMD) never go to an address that is not plantd's.
NoAttackerPeer == pinSrc # "atk"

\* §3.9: a pinned (session, addr) changes only after Switch quanta of silence
\* (a receiver restart that starts afresh is the only other way to re-pin).
SwitchOnlyAfterSilence ==
  [][(pinSid # 0 /\ pinSid' # 0 /\ <<pinSid', pinSrc'>> # <<pinSid, pinSrc>>) => quiet >= Switch]_vars

\* Sanity (expected to be violated): a legitimate plantd restart can be followed.
NeverSwitched == changes = 0
=============================================================================
