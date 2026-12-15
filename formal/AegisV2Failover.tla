--------------------------- MODULE AegisV2Failover ---------------------------
(***************************************************************************)
(* AEGIS-QNX v2 N+1 redundancy, as specified by docs/mega/CONTRACT.md      *)
(* §3.6, §3.9 (plantd SAFE_CMD rules) and §4.9 (ownership word, epochs,    *)
(* liveness = driving, promotion, respawn as standby, HANDBACK).           *)
(*                                                                         *)
(* This is a DESIGN model of the contract, written before qnx-core's v2    *)
(* code exists on this branch.  formal/REFINEMENT.md maps each action to   *)
(* the C function that has to implement it.                                *)
(*                                                                         *)
(* Time: synchronous 2 ms control ticks.  Within a tick every live         *)
(* controller takes its loop iteration (interleaved, so CAS/fencing races  *)
(* are explored); Tick ends the period, ages heartbeats and reaps SIGKILLed *)
(* processes.  A SIGKILLed process may still execute steps until it is     *)
(* reaped at the end of the tick (asynchronous kill, FAILOVER1-02).        *)
(*                                                                         *)
(* Faults (bounded by MaxFaults): an ineffective fencing SIGKILL,          *)
(* SIGKILL of any controller (active or                                   *)
(* standby: the standby is NOT assumed immortal, L-14), SIGSTOP-style hang *)
(* (Resume optional, never assumed: FAILOVER1-04), and an external process *)
(* squatting the control port (external bind failure / "undriven", L-04,   *)
(* L-05).  ExclusiveBind = FALSE models fd passing / SO_REUSEADDR, i.e. no *)
(* port exclusivity at all: then epoch fencing at the plant is the only    *)
(* arbiter, which is the point of v2.                                      *)
(*                                                                         *)
(* Switches used by the negative controls:                                 *)
(*   Fencing = FALSE          plant accepts any epoch (no fencing, NC)     *)
(*   DrivingLiveness = FALSE  v1 loop heartbeat, written before bind, no   *)
(*                            bind/send exit deadline (heartbeat-liveness) *)
(*   PromoteGrace = FALSE     promotion does not refresh drive_hb          *)
(*   SuperviseOnlyIfOwner = FALSE  a controller that has already been      *)
(*                            superseded (but not yet reaped or fenced)    *)
(*                            may still fence / respawn the standby        *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS MaxCtl,          \* controller incarnations (pids) available, incl. respawns
          MaxFaults,       \* environment faults injected in one behaviour
          MaxHandbacks,    \* operator HANDBACK commands in one behaviour
          Hang,            \* ticks of drive_hb age the standby tolerates (hang_ms / dt)
          ExitTicks,       \* ticks an active may fail to bind/send before CRITICAL+exit
          UndrivenBound,   \* claimed bound on ticks without an accepted SAFE_CMD
          Fencing, ExclusiveBind, DrivingLiveness, PromoteGrace,
          SuperviseOnlyIfOwner   \* re-read the word right before fencing/respawning the standby

ASSUME Hang >= 1 /\ ExitTicks >= 1 /\ MaxCtl >= 2

Ctl == 1..MaxCtl
Sq == 0                                  \* the squatter's socket (not a controller)
Cap(n, m) == IF n > m THEN m ELSE n
Max2(a, b) == IF a > b THEN a ELSE b

VARIABLES
  st,         \* [Ctl -> {"off","standby","active","exited"}]
  killed,     \* [Ctl -> BOOLEAN] SIGKILL delivered, not yet reaped
  hung,       \* [Ctl -> BOOLEAN] stopped: takes no steps
  pc,         \* [Ctl -> {"check","send"}] active loop position
  myEp,       \* [Ctl -> Nat] epoch this controller believes it drives with
  rec,        \* [Ctl -> 0..MaxCtl] peer pid recorded at start / at spawn (fence permission)
  bound,      \* holders of the control socket (subset of Ctl \cup {Sq})
  wOwner,     \* ownership word: pid field
  wEpoch,     \* ownership word: epoch field
  hbAge,      \* age (ticks) of drive_hb_ns (DrivingLiveness) or loop hb (NC)
  sbAge,      \* age (ticks) of the standby heartbeat
  noSend,     \* [Ctl -> 0..ExitTicks] ticks since this active last sent
  pMax,       \* plantd: max epoch accepted
  lastAcc,    \* plantd: controller whose SAFE_CMD was accepted last (ghost)
  retired,    \* ghost: controllers superseded at the plant by another controller
  zombieAcc,  \* ghost: plant accepted a SAFE_CMD from a retired controller
  gap,        \* ticks since the plant last accepted a SAFE_CMD
  accTick,    \* the plant accepted a SAFE_CMD in this tick
  critical,   \* a CRITICAL "cannot drive" alarm is raised (cleared when driving resumes)
  stepped,    \* controllers that completed their loop iteration in this tick
  faults, nextId, hbReq, handbacks

vars == <<st, killed, hung, pc, myEp, rec, bound, wOwner, wEpoch, hbAge, sbAge, noSend,
          pMax, lastAcc, retired, zombieAcc, gap, accTick, critical, stepped,
          faults, nextId, hbReq, handbacks>>

Present(c) == st[c] \in {"standby", "active"}            \* kill(pid,0) succeeds
Live(c)    == Present(c) /\ ~killed[c] /\ ~hung[c]       \* must run every tick
CanRun(c)  == Present(c) /\ ~hung[c] /\ c \notin stepped \* killed ones may still run
CanBind(c) == IF ExclusiveBind THEN bound \subseteq {c} ELSE TRUE
NoLive     == ~\E c \in Ctl : Live(c)

Init ==
  /\ st = [c \in Ctl |-> IF c = 1 THEN "active" ELSE IF c = 2 THEN "standby" ELSE "off"]
  /\ killed = [c \in Ctl |-> FALSE]
  /\ hung = [c \in Ctl |-> FALSE]
  /\ pc = [c \in Ctl |-> "check"]
  /\ myEp = [c \in Ctl |-> IF c = 1 THEN 1 ELSE 0]
  /\ rec = [c \in Ctl |-> IF c = 1 THEN 2 ELSE IF c = 2 THEN 1 ELSE 0]
  /\ bound = {1}
  /\ wOwner = 1 /\ wEpoch = 1
  /\ hbAge = 0 /\ sbAge = 0
  /\ noSend = [c \in Ctl |-> 0]
  /\ pMax = 0 /\ lastAcc = 0 /\ retired = {} /\ zombieAcc = FALSE
  /\ gap = 0 /\ accTick = FALSE /\ critical = FALSE
  /\ stepped = {}
  /\ faults = 0 /\ nextId = 3 /\ hbReq = FALSE /\ handbacks = 0

(************************* active controller *******************************)
\* Loop iteration, first half: ownership check, HANDBACK, bind.
ACheck(c) ==
  /\ CanRun(c) /\ st[c] = "active" /\ pc[c] = "check"
  /\ IF ~(wOwner = c /\ wEpoch = myEp[c])
       THEN \* fenced: the word belongs to someone else -> exit quietly
            /\ st' = [st EXCEPT ![c] = "exited"] /\ bound' = bound \ {c}
            /\ stepped' = stepped \cup {c}
            /\ UNCHANGED <<pc, wOwner, wEpoch, hbAge, critical, hbReq>>
       ELSE IF hbReq /\ sbAge <= Hang /\ Present(rec[c]) /\ st[rec[c]] = "standby"
         THEN \* HANDBACK, make-before-break: CAS the word to the standby
              \* (epoch+1); the standby drives from its next iteration,
              \* this controller is fenced at its next check.
              /\ wOwner' = rec[c] /\ wEpoch' = wEpoch + 1 /\ hbReq' = FALSE
              /\ stepped' = stepped \cup {c}
              /\ UNCHANGED <<st, bound, pc, hbAge, critical>>
         ELSE /\ UNCHANGED <<wOwner, wEpoch, hbReq>>
              /\ hbAge' = IF DrivingLiveness THEN hbAge ELSE 0   \* v1: hb before bind
              /\ IF c \in bound
                   THEN pc' = [pc EXCEPT ![c] = "send"]
                        /\ UNCHANGED <<st, bound, stepped, critical>>
                   ELSE IF CanBind(c)
                     THEN /\ bound' = bound \cup {c} /\ pc' = [pc EXCEPT ![c] = "send"]
                          /\ UNCHANGED <<st, stepped, critical>>
                     ELSE IF DrivingLiveness /\ noSend[c] >= ExitTicks
                       THEN \* cannot bind/send for 50 ms: CRITICAL and exit
                            /\ critical' = TRUE
                            /\ st' = [st EXCEPT ![c] = "exited"] /\ bound' = bound \ {c}
                            /\ stepped' = stepped \cup {c}
                            /\ UNCHANGED pc
                       ELSE /\ stepped' = stepped \cup {c}
                            /\ UNCHANGED <<st, bound, pc, critical>>
  /\ UNCHANGED <<killed, hung, myEp, rec, sbAge, noSend, pMax, lastAcc, retired, zombieAcc,
                 gap, accTick, faults, nextId, handbacks>>

\* Loop iteration, second half: send SAFE_CMD(epoch), plant receive rule,
\* then supervise / respawn the standby.
ASend(c) ==
  /\ CanRun(c) /\ st[c] = "active" /\ pc[c] = "send"
  /\ LET acc == ~Fencing \/ myEp[c] >= pMax
         s == rec[c]
         owner == ~SuperviseOnlyIfOwner \/ (wOwner = c /\ wEpoch = myEp[c])
         sbDead == ~Present(s) \/ st[s] # "standby"
         sbHung == owner /\ ~sbDead /\ sbAge > Hang
         spawn == owner /\ (sbDead \/ sbHung) /\ nextId <= MaxCtl
     IN /\ pMax' = IF acc THEN Max2(pMax, myEp[c]) ELSE pMax
        /\ lastAcc' = IF acc THEN c ELSE lastAcc
        /\ retired' = IF acc /\ lastAcc # 0 /\ lastAcc # c THEN retired \cup {lastAcc} ELSE retired
        /\ zombieAcc' = (zombieAcc \/ (acc /\ c \in retired))
        /\ accTick' = (accTick \/ acc)
        /\ critical' = IF acc THEN FALSE ELSE critical
        /\ hbAge' = IF DrivingLiveness THEN 0 ELSE hbAge   \* drive_hb after a sent command
        /\ noSend' = [noSend EXCEPT ![c] = 0]
        \* standby supervision: fence a hung recorded standby, respawn a new standby
        /\ killed' = IF sbHung THEN [killed EXCEPT ![s] = TRUE] ELSE killed
        /\ st' = IF spawn THEN [st EXCEPT ![nextId] = "standby"] ELSE st
        /\ rec' = IF spawn THEN [rec EXCEPT ![nextId] = c, ![c] = nextId] ELSE rec
        /\ nextId' = IF spawn THEN nextId + 1 ELSE nextId
        /\ sbAge' = IF spawn THEN 0 ELSE sbAge
  /\ pc' = [pc EXCEPT ![c] = "check"]
  /\ stepped' = stepped \cup {c}
  /\ UNCHANGED <<hung, myEp, bound, wOwner, wEpoch, gap, faults, hbReq, handbacks>>

(************************* standby controller ******************************)
SStep(s) ==
  /\ CanRun(s) /\ st[s] = "standby"
  /\ sbAge' = 0
  /\ stepped' = stepped \cup {s}
  /\ IF wOwner = s
       THEN \* HANDBACK granted to me: become active with the word's epoch
            /\ st' = [st EXCEPT ![s] = "active"] /\ myEp' = [myEp EXCEPT ![s] = wEpoch]
            /\ pc' = [pc EXCEPT ![s] = "check"] /\ noSend' = [noSend EXCEPT ![s] = 0]
            /\ hbAge' = 0
            /\ UNCHANGED <<killed, wOwner, wEpoch, faults>>
       ELSE LET a == wOwner IN
            IF ~Present(a) \/ hbAge > Hang
              THEN \* promote: fence only the pid recorded at my start, CAS epoch+1
                   \* The SIGKILL may be ineffective (EPERM, stuck teardown: FAILOVER1-08);
                   \* that is an environment fault, counted against MaxFaults.
                   /\ \/ /\ killed' = IF Present(a) /\ a = rec[s] THEN [killed EXCEPT ![a] = TRUE] ELSE killed
                         /\ UNCHANGED faults
                      \/ /\ Present(a) /\ a = rec[s] /\ faults < MaxFaults
                         /\ faults' = faults + 1 /\ UNCHANGED killed
                   /\ wOwner' = s /\ wEpoch' = wEpoch + 1
                   /\ st' = [st EXCEPT ![s] = "active"] /\ myEp' = [myEp EXCEPT ![s] = wEpoch + 1]
                   /\ pc' = [pc EXCEPT ![s] = "check"] /\ noSend' = [noSend EXCEPT ![s] = 0]
                   /\ hbAge' = IF PromoteGrace THEN 0 ELSE hbAge
              ELSE UNCHANGED <<killed, wOwner, wEpoch, st, myEp, pc, noSend, hbAge, faults>>
  /\ UNCHANGED <<hung, rec, bound, pMax, lastAcc, retired, zombieAcc, gap, accTick, critical,
                 nextId, hbReq, handbacks>>

(************************* time ********************************************)
Tick ==
  /\ \A c \in Ctl : Live(c) => c \in stepped
  /\ stepped' = {}
  /\ hbAge' = Cap(hbAge + 1, Hang + 1)
  /\ sbAge' = Cap(sbAge + 1, Hang + 1)
  \* ticks are counted only while at least one controller is alive and running;
  \* a period with none is a double fault (resmgr NO ACTIVE CONTROLLER audit)
  /\ gap' = IF accTick \/ NoLive THEN 0 ELSE Cap(gap + 1, UndrivenBound + 1)
  /\ accTick' = FALSE
  /\ noSend' = [c \in Ctl |-> IF st[c] = "active" THEN Cap(noSend[c] + 1, ExitTicks) ELSE 0]
  \* end of period: every SIGKILLed process has been reaped, its socket closed
  /\ st' = [c \in Ctl |-> IF killed[c] /\ Present(c) THEN "exited" ELSE st[c]]
  /\ killed' = [c \in Ctl |-> FALSE]
  /\ bound' = bound \ {c \in Ctl : killed[c]}
  /\ UNCHANGED <<hung, pc, myEp, rec, wOwner, wEpoch, pMax, lastAcc, retired, zombieAcc,
                 critical, faults, nextId, hbReq, handbacks>>

(************************* environment *************************************)
Fault == faults < MaxFaults /\ faults' = faults + 1

Kill(c) ==      \* slay -9 of any controller, active or standby
  /\ Fault /\ Present(c) /\ ~killed[c]
  /\ killed' = [killed EXCEPT ![c] = TRUE]
  /\ UNCHANGED <<st, hung, pc, myEp, rec, bound, wOwner, wEpoch, hbAge, sbAge, noSend, pMax,
                 lastAcc, retired, zombieAcc, gap, accTick, critical, stepped, nextId, hbReq, handbacks>>

Hang_(c) ==     \* SIGSTOP / starvation; may never end
  /\ Fault /\ Present(c) /\ ~hung[c]
  /\ hung' = [hung EXCEPT ![c] = TRUE]
  /\ UNCHANGED <<st, killed, pc, myEp, rec, bound, wOwner, wEpoch, hbAge, sbAge, noSend, pMax,
                 lastAcc, retired, zombieAcc, gap, accTick, critical, stepped, nextId, hbReq, handbacks>>

Resume(c) ==    \* not fair: a hang may be permanent
  /\ hung[c] /\ hung' = [hung EXCEPT ![c] = FALSE]
  /\ UNCHANGED <<st, killed, pc, myEp, rec, bound, wOwner, wEpoch, hbAge, sbAge, noSend, pMax,
                 lastAcc, retired, zombieAcc, gap, accTick, critical, stepped, faults, nextId,
                 hbReq, handbacks>>

Squat ==        \* another local process binds the control port (L-05)
  /\ Fault /\ Sq \notin bound /\ (ExclusiveBind => bound = {})
  /\ bound' = bound \cup {Sq}
  /\ UNCHANGED <<st, killed, hung, pc, myEp, rec, wOwner, wEpoch, hbAge, sbAge, noSend, pMax,
                 lastAcc, retired, zombieAcc, gap, accTick, critical, stepped, nextId, hbReq, handbacks>>

Unsquat ==      \* not fair: the squatter may hold the port for good
  /\ Sq \in bound /\ bound' = bound \ {Sq}
  /\ UNCHANGED <<st, killed, hung, pc, myEp, rec, wOwner, wEpoch, hbAge, sbAge, noSend, pMax,
                 lastAcc, retired, zombieAcc, gap, accTick, critical, stepped, faults, nextId,
                 hbReq, handbacks>>

HandbackCmd ==  \* operator writes HANDBACK to /dev/aegis/cmd
  /\ handbacks < MaxHandbacks /\ ~hbReq
  /\ hbReq' = TRUE /\ handbacks' = handbacks + 1
  /\ UNCHANGED <<st, killed, hung, pc, myEp, rec, bound, wOwner, wEpoch, hbAge, sbAge, noSend,
                 pMax, lastAcc, retired, zombieAcc, gap, accTick, critical, stepped, faults, nextId>>

System == \E c \in Ctl : ACheck(c) \/ ASend(c) \/ SStep(c)
Environment ==
  \/ \E c \in Ctl : Kill(c) \/ Hang_(c) \/ Resume(c)
  \/ Squat \/ Unsquat \/ HandbackCmd

Next == System \/ Tick \/ Environment

Fairness ==
  /\ \A c \in Ctl : WF_vars(ACheck(c)) /\ WF_vars(ASend(c)) /\ WF_vars(SStep(c))
  /\ WF_vars(Tick)

Spec == Init /\ [][Next]_vars /\ Fairness

(************************* properties **************************************)
TypeOK ==
  /\ st \in [Ctl -> {"off", "standby", "active", "exited"}]
  /\ bound \subseteq (Ctl \cup {Sq})
  /\ wOwner \in Ctl /\ hbAge \in 0..(Hang + 1) /\ gap \in 0..(UndrivenBound + 1)
  /\ faults \in 0..MaxFaults

\* "Never two drivers accepted by the plant": the plant's accepted SAFE_CMD
\* stream is a sequence of single-controller blocks; once controller B's
\* command has been accepted after A's, nothing from A is ever accepted again.
NeverTwoDriversAccepted == ~zombieAcc

\* Epochs are unique: no two controllers ever drive believing in the same epoch.
EpochUnique ==
  \A c, d \in Ctl : (c # d /\ st[c] = "active" /\ st[d] = "active") => myEp[c] # myEp[d]

\* "Never undriven longer than the bound": counted over ticks in which at least
\* one controller is alive and running (a tick with none is a double fault,
\* covered by the resmgr's NO ACTIVE CONTROLLER audit, outside this model),
\* unless a CRITICAL cannot-drive alarm is raised.
BoundedUndriven == gap <= UndrivenBound \/ critical \/ NoLive

\* Liveness: the arm is driven again, or the stack says loudly that it cannot.
EventuallyDrivenOrAlarmed == []<>(accTick \/ critical \/ NoLive)
=============================================================================
