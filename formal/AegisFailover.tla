---------------------------- MODULE AegisFailover ----------------------------
(***************************************************************************)
(* Model of the AEGIS-QNX N+1 failover / handover protocol, one atomic     *)
(* action per 1 kHz loop iteration as written in                           *)
(*   qnx_target/src/safety_supervisor.c   (primary incarnations, by pid)   *)
(*   qnx_target/src/shadow_controller.c   (the N+1 shadow)                 *)
(*   qnx_target/src/aegis_shm.h            (aegis_other_instance)          *)
(*                                                                         *)
(* The UDP control port is modelled as the set of processes bound to it.  *)
(* ExclusiveBind = TRUE is the shipped code (no SO_REUSEADDR, FD_CLOEXEC); *)
(* FALSE is the negative control: TLC must then find a dual-drive trace.   *)
(* FenceAwareHandover = FALSE is the pre-fix shadow, which could hand the  *)
(* port back to the primary it had just SIGKILLed (TLC finds that trace). *)
(*                                                                         *)
(* Time is abstracted to heartbeat ages 0 (fresh), 1 (late: tolerated),    *)
(* 2 (past the hang fence). A running primary's heartbeat aging at all is *)
(* an emulator stall and counts as a fault. Faults are bounded by MaxFaults  *)
(* so liveness can be checked once the environment calms down.            *)
(* Assumption: the shadow itself does not crash (single-fault N+1 design).*)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS MaxFaults, MaxPid, ExclusiveBind, FenceAwareHandover

Pids == 1..MaxPid
Shadow == MaxPid + 1     \* not a pid: the shadow's socket handle
None == 0

VARIABLES
  alive,      \* [Pids -> BOOLEAN]  process exists (kill(pid,0) succeeds)
  killed,     \* [Pids -> BOOLEAN]  SIGKILL delivered, not yet reaped
  hung,       \* [Pids -> BOOLEAN]  descheduled / stopped: takes no steps
  ppc,        \* [Pids -> {"init","top","drive"}] primary program counter
  phand,      \* [Pids -> BOOLEAN]  primary's local `handover` flag
  bound,      \* SUBSET (Pids \cup {Shadow}): holders of UDP :5555
  owner,      \* shm->port_owner \in {"none","primary","shadow"}
  ppid,       \* shm->primary_pid
  hreq,       \* shm->handover_req
  sactive,    \* shm->shadow_active
  hbAge,      \* age of shm->primary_hb_ns
  sact,       \* shadow's local `active`
  spc,        \* shadow program counter {"top","drive"}
  hoPending,  \* shadow's handover_ns != 0
  hoAge,      \* age of handover_ns
  fenced,     \* shadow's fenced_pid
  rpending,   \* shadow's respawn_pending
  spawned,    \* pid of the last child posix_spawn'ed (None if none)
  nextPid,    \* next pid posix_spawn hands out
  faults      \* faults injected so far

vars == <<alive, killed, hung, ppc, phand, bound, owner, ppid, hreq, sactive, hbAge,
          sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

PidAlive(p) == p \in Pids /\ alive[p]
Runnable(p) == alive[p] /\ ~hung[p]
CanBind == IF ExclusiveBind THEN bound = {} ELSE TRUE
Exit(p) == /\ alive' = [alive EXCEPT ![p] = FALSE]
           /\ killed' = [killed EXCEPT ![p] = FALSE]
           /\ bound' = bound \ {p}

Init ==
  /\ alive = [p \in Pids |-> p = 1]
  /\ killed = [p \in Pids |-> FALSE]
  /\ hung = [p \in Pids |-> FALSE]
  /\ ppc = [p \in Pids |-> IF p = 1 THEN "top" ELSE "init"]
  /\ phand = [p \in Pids |-> FALSE]
  /\ bound = {1}
  /\ owner = "primary"
  /\ ppid = 1
  /\ hreq = FALSE
  /\ sactive = FALSE
  /\ hbAge = 0
  /\ sact = FALSE
  /\ spc = "top"
  /\ hoPending = FALSE
  /\ hoAge = 0
  /\ fenced = None
  /\ rpending = FALSE
  /\ spawned = None
  /\ nextPid = 2
  /\ faults = 0

(*************************** primary: safety_supervisor.c ****************************)
PStartOk(p) ==
  LET h == owner = "shadow" /\ sactive IN
  /\ ppid' = p
  /\ hbAge' = 0
  /\ phand' = [phand EXCEPT ![p] = h]
  /\ hreq' = (hreq \/ h)
  /\ ppc' = [ppc EXCEPT ![p] = "top"]
  /\ UNCHANGED <<alive, killed, hung, bound, owner>>

\* Cold path: single-instance check, register pid + heartbeat, request handover.
PStart(p) ==
  /\ Runnable(p) /\ ppc[p] = "init"
  /\ IF PidAlive(ppid) /\ ppid # p /\ hbAge < 2
       THEN \/ /\ Exit(p)                       \* "refusing to start"
               /\ UNCHANGED <<hung, ppc, phand, owner, ppid, hreq, hbAge>>
            \/ /\ hbAge > 0                     \* heartbeat older than 100 ms: allowed
               /\ PStartOk(p)
       ELSE PStartOk(p)
  /\ UNCHANGED <<sactive, sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

\* One loop iteration up to the split-brain guard; "drive" = aegis_ctrl_step() next.
PTop(p) ==
  /\ Runnable(p) /\ ppc[p] = "top"
  /\ IF ppid # p
       THEN /\ Exit(p)                                         \* superseded
            /\ UNCHANGED <<hung, ppc, phand, owner, hreq, hbAge>>
       ELSE /\ hbAge' = 0
            /\ IF p \notin bound
                 THEN IF phand[p] /\ owner = "shadow"
                        THEN UNCHANGED <<alive, killed, hung, ppc, phand, bound, owner, hreq>>
                        ELSE IF CanBind
                          THEN /\ bound' = bound \cup {p}
                               /\ owner' = "primary"
                               /\ hreq' = FALSE
                               /\ phand' = [phand EXCEPT ![p] = FALSE]
                               /\ ppc' = [ppc EXCEPT ![p] = "drive"]
                               /\ UNCHANGED <<alive, killed, hung>>
                          ELSE UNCHANGED <<alive, killed, hung, ppc, phand, bound, owner, hreq>>
                 ELSE IF owner # "primary"
                        THEN /\ Exit(p)                        \* port ownership lost
                             /\ UNCHANGED <<hung, ppc, phand, owner, hreq>>
                        ELSE /\ ppc' = [ppc EXCEPT ![p] = "drive"]
                             /\ UNCHANGED <<alive, killed, hung, phand, bound, owner, hreq>>
  /\ UNCHANGED <<ppid, sactive, sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

PDrive(p) ==
  /\ Runnable(p) /\ ppc[p] = "drive"
  /\ ppc' = [ppc EXCEPT ![p] = "top"]
  /\ UNCHANGED <<alive, killed, hung, phand, bound, owner, ppid, hreq, sactive, hbAge,
                 sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

(*************************** shadow: shadow_controller.c *****************************)
SPromote(fence) ==
  /\ killed' = IF fence THEN [killed EXCEPT ![ppid] = TRUE] ELSE killed
  /\ fenced' = IF fence THEN ppid ELSE fenced
  /\ owner' = "shadow"
  /\ sactive' = TRUE
  /\ sact' = TRUE
  /\ hoPending' = FALSE
  /\ rpending' = FALSE

\* Standby iteration: handover-timeout fence, or heartbeat checks, or promote.
SStandby ==
  /\ ~sact /\ spc = "top"
  /\ IF hoPending /\ owner = "primary"
       THEN /\ hoPending' = FALSE                              \* handover confirmed
            /\ UNCHANGED <<killed, owner, sactive, sact, fenced, rpending>>
       ELSE IF hoPending /\ hoAge = 2
         THEN SPromote(PidAlive(ppid))                         \* handover timeout
         ELSE IF hbAge < 1 \/ (PidAlive(ppid) /\ hbAge = 1)
           THEN UNCHANGED <<killed, owner, sactive, sact, hoPending, fenced, rpending>>
           ELSE SPromote(PidAlive(ppid))                       \* gone, or hung: fence
  /\ UNCHANGED <<alive, hung, ppc, phand, bound, ppid, hreq, hbAge, spc, hoAge, spawned, nextPid, faults>>

\* Active iteration up to aegis_ctrl_step(): bind (or wait for the port).
SActive ==
  /\ sact /\ spc = "top"
  /\ IF Shadow \in bound
       THEN spc' = "drive" /\ UNCHANGED bound
       ELSE IF CanBind
         THEN bound' = bound \cup {Shadow} /\ spc' = "drive"
         ELSE UNCHANGED <<bound, spc>>
  /\ UNCHANGED <<alive, killed, hung, ppc, phand, owner, ppid, hreq, sactive, hbAge,
                 sact, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

\* After aegis_ctrl_step(): respawn trigger, then handover check.
SAfterDrive ==
  /\ sact /\ spc = "drive"
  /\ LET \* RESPAWN_RETRY_NS backoff outlasts SIGKILL delivery: no retry while a
         \* fenced process is still being reaped (timing assumption, see README).
         retry == rpending /\ spawned # None /\ ~PidAlive(spawned) /\ \A q \in Pids : ~killed[q]
         rp == rpending /\ ~retry
         canSpawn == ~rp /\ (ppid = fenced \/ ~PidAlive(ppid)) /\ nextPid <= MaxPid
         doHandover == hreq /\ (FenceAwareHandover => ppid # fenced) /\ PidAlive(ppid) /\ hbAge = 0
     IN /\ alive' = IF canSpawn THEN [alive EXCEPT ![nextPid] = TRUE] ELSE alive
        /\ spawned' = IF canSpawn THEN nextPid ELSE spawned
        /\ nextPid' = IF canSpawn THEN nextPid + 1 ELSE nextPid
        /\ IF doHandover
             THEN /\ bound' = bound \ {Shadow}
                  /\ sactive' = FALSE
                  /\ owner' = "none"
                  /\ sact' = FALSE
                  /\ rpending' = FALSE
                  /\ hoPending' = TRUE
                  /\ hoAge' = 0
             ELSE /\ rpending' = (rp \/ canSpawn)
                  /\ UNCHANGED <<bound, sactive, owner, sact, hoPending, hoAge>>
  /\ spc' = "top"
  /\ UNCHANGED <<killed, hung, ppc, phand, ppid, hreq, hbAge, fenced, faults>>

(*************************** environment *********************************************)
Fault(change) == faults < MaxFaults /\ faults' = faults + 1 /\ change

Kill(p) ==       \* slay -9 safety_supervisor (or a respawned child crashing)
  /\ Fault(alive[p] /\ ~killed[p] /\ killed' = [killed EXCEPT ![p] = TRUE])
  /\ UNCHANGED <<alive, hung, ppc, phand, bound, owner, ppid, hreq, sactive, hbAge,
                 sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid>>

Hang(p) ==
  /\ Fault(alive[p] /\ ~hung[p] /\ hung' = [hung EXCEPT ![p] = TRUE])
  /\ UNCHANGED <<alive, killed, ppc, phand, bound, owner, ppid, hreq, sactive, hbAge,
                 sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid>>

Resume(p) ==
  /\ hung[p] /\ hung' = [hung EXCEPT ![p] = FALSE]
  /\ UNCHANGED <<alive, killed, ppc, phand, bound, owner, ppid, hreq, sactive, hbAge,
                 sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

Reap(p) ==       \* SIGKILL completes: fds (the socket) close, pid disappears
  /\ alive[p] /\ killed[p]
  /\ Exit(p)
  /\ UNCHANGED <<hung, ppc, phand, owner, ppid, hreq, sactive, hbAge,
                 sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid, faults>>

Starved(p) == ~PidAlive(p) \/ hung[p]

AgeHb ==         \* a 1 kHz primary beats every tick: any aging while it runs is a stall
  /\ hbAge < 2
  /\ IF ~Starved(ppid)
       THEN Fault(hbAge' = 2)
       ELSE hbAge' = hbAge + 1 /\ UNCHANGED faults
  /\ UNCHANGED <<alive, killed, hung, ppc, phand, bound, owner, ppid, hreq, sactive,
                 sact, spc, hoPending, hoAge, fenced, rpending, spawned, nextPid>>

AgeHandover ==
  /\ hoPending /\ hoAge < 2
  /\ IF hoAge = 1 /\ ~Starved(ppid)
       THEN Fault(hoAge' = 2)
       ELSE hoAge' = hoAge + 1 /\ UNCHANGED faults
  /\ UNCHANGED <<alive, killed, hung, ppc, phand, bound, owner, ppid, hreq, sactive, hbAge,
                 sact, spc, hoPending, fenced, rpending, spawned, nextPid>>

System ==
  \/ \E p \in Pids : PStart(p) \/ PTop(p) \/ PDrive(p)
  \/ SStandby \/ SActive \/ SAfterDrive

Environment ==
  \/ \E p \in Pids : Kill(p) \/ Hang(p) \/ Resume(p) \/ Reap(p)
  \/ AgeHb \/ AgeHandover

Next == System \/ Environment

Fairness ==
  /\ \A p \in Pids : WF_vars(PStart(p)) /\ WF_vars(PTop(p)) /\ WF_vars(PDrive(p))
                     /\ WF_vars(Reap(p)) /\ WF_vars(Resume(p))
  /\ WF_vars(SStandby) /\ WF_vars(SActive) /\ WF_vars(SAfterDrive)
  /\ WF_vars(AgeHb) /\ WF_vars(AgeHandover)

Spec == Init /\ [][Next]_vars /\ Fairness

(*************************** properties **********************************************)
TypeOK ==
  /\ bound \subseteq (Pids \cup {Shadow})
  /\ owner \in {"none", "primary", "shadow"}
  /\ ppid \in Pids /\ hbAge \in 0..2 /\ hoAge \in 0..2
  /\ faults \in 0..MaxFaults

PrimaryDrives(p) == ppc[p] = "drive" /\ alive[p]
ShadowDrives == spc = "drive"
Drivers == {p \in Pids : PrimaryDrives(p)} \cup (IF ShadowDrives THEN {Shadow} ELSE {})

\* Safety: torque reaches the plant from at most one controller at any instant.
NoSplitBrain == Cardinality(Drivers) <= 1

\* Safety: whoever is about to drive holds the exclusive port.
DriverHoldsPort == Drivers \subseteq bound

\* Safety: the shadow never returns control to a primary it fenced.
NeverHandOverToFenced == hoPending => ppid # fenced

\* Liveness: the arm is never left undriven for good.
AlwaysEventuallyDriven == []<>(Drivers # {})

\* Liveness: once faults stop, control is handed back to a clean primary for good.
EventuallyPrimaryForGood == <>[](owner = "primary" /\ ~sact)
=============================================================================
