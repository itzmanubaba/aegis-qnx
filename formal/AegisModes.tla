----------------------------- MODULE AegisModes -----------------------------
(***************************************************************************)
(* The v2 shield's stop / recovery state machine for one controller, as   *)
(* specified by docs/mega/CONTRACT.md §3.9 (policy record freshness),      *)
(* §4.4 (SSM: HUMAN_SLOW / PROTECTIVE_STOP with resume hysteresis), §4.6   *)
(* (SS1/SS2/STO, WATCHDOG, POLICY_FAULT, RECOVERY with 5 fresh records and *)
(* a ramp, ESTOP latched on a fresh segment and released only by RESET     *)
(* then ENABLE within a window) and §4.7 (state priority).                 *)
(*                                                                         *)
(* One step = one 2 ms control tick.  The environment chooses, per tick:   *)
(*   rec : what the newest embedded policy record says                     *)
(*         "none"      no new policy_seq (normal between 10 ms records)    *)
(*         "fresh"     new policy_seq, VALID, not WARMING, same session    *)
(*         "warming"   new policy_seq, WARMING set                         *)
(*         "invalid"   new policy_seq, VALID == 0                          *)
(*         "nonfinite" non-finite tau_ai under a valid MAC                 *)
(*         "newsess"   first record of a new policy_session (worker died   *)
(*                     and the hot standby took over, or a respawn), WARMING*)
(*   hum : "clear" (s = 1), "slow" (0 < s < 1, d_eff > d_stop + 0.05),     *)
(*         "near" (0 < s, d_eff <= d_stop + 0.05: the hysteresis band),    *)
(*         "stop" (s = 0), "lost" (HUMAN_SENSOR bit cleared: d_h = 0)      *)
(*   enc : "ok" or "bad" (non-finite / implausible encoder state)          *)
(*   op  : "none", "latch" (UDP ESTOP_LATCH or /dev/aegis/estop),          *)
(*         "reset", "enable" (/dev/aegis/estop_reset)                      *)
(* Ticks are abstracted: WD, Win, PFClear, ResumeTicks, RampTicks are small *)
(* stand-ins for 25 ms, 10 s, 1 s, 300 ms, 300 ms.                         *)
(*                                                                         *)
(* Implementation knobs (the negative controls flip one of them):         *)
(*   NeedFresh      fresh records required before the ramp (contract: 5)   *)
(*   ResumeTicks    clear ticks required to leave PROTECTIVE_STOP          *)
(*   UseBand        "near" (inside d_stop + 0.05) breaks the resume count  *)
(*   TwoStepRelease ESTOP needs RESET then ENABLE (FALSE = v1 single write)*)
(* The properties use the CONTRACT values (SpecFresh, SpecResume) and      *)
(* ghost counters that are independent of the implementation counters.    *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS WD, Win, PFClear, RampTicks, ResumeTicks, NeedFresh, UseBand, TwoStepRelease,
          SpecFresh, SpecResume,
          RecSet, HumSet, EncSet, OpSet   \* environment alphabets used in this run

Recs == {"none", "fresh", "warming", "invalid", "nonfinite", "newsess"}
Hums == {"clear", "slow", "near", "stop", "lost"}
Encs == {"ok", "bad"}
Ops  == {"none", "latch", "reset", "enable"}
Cap(n, m) == IF n > m THEN m ELSE n
ASSUME RecSet \subseteq Recs /\ HumSet \subseteq Hums /\ EncSet \subseteq Encs /\ OpSet \subseteq Ops

VARIABLES
  estop, armed, armAge,          \* ESTOP latch and the RESET->ENABLE window
  stale,                         \* ticks since the last NEW accepted policy_seq
  pfault, pfAge,                 \* POLICY_FAULT and its age
  sfault, badRun,                \* SENSOR_FAULT and consecutive bad encoder ticks
  pstop, clearRun,               \* PROTECTIVE_STOP and the resume counter
  needRec, freshRun, ramp,       \* RECOVERY: needed, fresh records counted, ramp progress
  auth,                          \* output: "full" "slow" "ramp" "hold" (SS1/SS2) "sto" (STO+brake)
  lastRec, lastHum, lastEnc, lastOp,
  gFresh, gClear,                \* ghosts: consecutive fresh records / clear ticks (spec view)
  atBoot                         \* ghost: no tick has run yet

vars == <<estop, armed, armAge, stale, pfault, pfAge, sfault, badRun, pstop, clearRun,
          needRec, freshRun, ramp, auth, lastRec, lastHum, lastEnc, lastOp, gFresh, gClear, atBoot>>

Init ==
  /\ estop = TRUE /\ armed = FALSE /\ armAge = 0     \* a fresh shm segment starts LATCHED
  /\ stale = WD + 1                                  \* no policy record yet
  /\ pfault = FALSE /\ pfAge = 0
  /\ sfault = FALSE /\ badRun = 0
  /\ pstop = FALSE /\ clearRun = 0
  /\ needRec = TRUE /\ freshRun = 0 /\ ramp = 0
  /\ auth = "sto"
  /\ lastRec = "none" /\ lastHum = "clear" /\ lastEnc = "ok" /\ lastOp = "none"
  /\ gFresh = 0 /\ gClear = 0
  /\ atBoot = TRUE

Step(rec, hum, enc, op) ==
  \* ---- 1. operator: latch always wins; reset arms; enable releases ----
  LET estop1 == IF op = "latch" THEN TRUE
                ELSE IF op = "enable" /\ estop
                        /\ (TwoStepRelease => (armed /\ armAge <= Win)) THEN FALSE
                ELSE estop
      released == estop /\ ~estop1
      armed1 == IF op = "latch" \/ released THEN FALSE
                ELSE IF op = "reset" /\ estop THEN TRUE ELSE armed
      armAge1 == IF op = "reset" THEN 0 ELSE Cap(armAge + 1, Win + 1)
      \* ---- 2. encoders: 3 consecutive bad states -> SENSOR_FAULT ----
      badRun1 == IF enc = "bad" THEN Cap(badRun + 1, 3) ELSE 0
      sfault1 == IF enc = "bad" THEN (sfault \/ badRun1 >= 3) ELSE FALSE
      \* ---- 3. policy record ----
      isNew == rec # "none"
      stale1 == IF isNew THEN 0 ELSE Cap(stale + 1, WD + 1)
      watchdog == stale1 > WD
      newFault == rec \in {"invalid", "nonfinite"}
      pfault1 == IF newFault THEN TRUE
                 ELSE IF rec = "newsess" THEN FALSE          \* a new session clears it
                 ELSE IF pfault /\ pfAge + 1 >= PFClear THEN FALSE
                 ELSE pfault
      pfAge1 == IF newFault THEN 0 ELSE Cap(pfAge + 1, PFClear)
      breaks == rec \in {"warming", "invalid", "nonfinite", "newsess"} \/ watchdog
      freshRun1 == IF breaks THEN 0 ELSE IF rec = "fresh" THEN Cap(freshRun + 1, NeedFresh) ELSE freshRun
      \* ---- 4. humans (SSM) ----
      hstop == hum \in {"stop", "lost"}
      clearTick == hum \in {"clear", "slow"} \/ (~UseBand /\ hum = "near")
      clearRun1 == IF clearTick THEN Cap(clearRun + 1, ResumeTicks) ELSE 0
      pstop1 == IF hstop THEN TRUE ELSE IF pstop /\ clearRun1 >= ResumeTicks THEN FALSE ELSE pstop
      \* ---- 5. any stop condition forces a RECOVERY afterwards ----
      stopped == estop1 \/ sfault1 \/ pfault1 \/ watchdog \/ pstop1
      needRec1 == stopped \/ rec = "newsess" \/ needRec
      ramp1 == IF stopped \/ ~needRec1 THEN 0
               ELSE IF freshRun1 >= NeedFresh THEN Cap(ramp + 1, RampTicks) ELSE 0
      done == ~stopped /\ needRec1 /\ ramp1 >= RampTicks
      needRec2 == needRec1 /\ ~done
      auth1 == IF estop1 \/ sfault1 THEN "sto"
               ELSE IF stopped THEN "hold"
               ELSE IF needRec2 THEN (IF ramp1 > 0 THEN "ramp" ELSE "hold")
               ELSE IF hum # "clear" THEN "slow"
               ELSE "full"
  IN /\ estop' = estop1 /\ armed' = armed1 /\ armAge' = armAge1
     /\ badRun' = badRun1 /\ sfault' = sfault1
     /\ stale' = stale1 /\ pfault' = pfault1 /\ pfAge' = pfAge1
     /\ freshRun' = (IF done THEN 0 ELSE freshRun1)
     /\ clearRun' = clearRun1 /\ pstop' = pstop1
     /\ needRec' = needRec2 /\ ramp' = (IF done THEN 0 ELSE ramp1)
     /\ auth' = auth1
     /\ lastRec' = rec /\ lastHum' = hum /\ lastEnc' = enc /\ lastOp' = op
     /\ gFresh' = (IF rec \in {"warming", "invalid", "nonfinite", "newsess"} \/ watchdog THEN 0
                   ELSE IF rec = "fresh" THEN Cap(gFresh + 1, SpecFresh) ELSE gFresh)
     /\ atBoot' = FALSE
     /\ gClear' = (IF hum \in {"clear", "slow"} THEN Cap(gClear + 1, SpecResume) ELSE 0)

Next == \E rec \in RecSet, hum \in HumSet, enc \in EncSet, op \in OpSet : Step(rec, hum, enc, op)

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

(******************************* properties ********************************)
Stopped == estop \/ sfault \/ pfault \/ stale > WD \/ pstop

\* A fresh shared-memory segment starts with ESTOP latched (checked on Init).
EstopLatchedAtBoot == atBoot => (estop /\ auth = "sto")

\* ESTOP is never cleared except by ENABLE after a RESET inside the window.
EstopReleaseNeedsResetEnable ==
  [][(estop /\ ~estop') => (lastOp' = "enable" /\ armed /\ armAge <= Win)]_vars

\* No torque authority (full, slow or ramp) while any stop condition holds.
NoAuthorityWhileStopped == Stopped => auth \in {"hold", "sto"}

\* ESTOP and SENSOR_FAULT always end in STO + brake.
EstopMeansSTO == (estop \/ sfault) => auth = "sto"

\* WATCHDOG: no new policy_seq for more than WD ticks never keeps authority.
WatchdogHolds == stale > WD => auth \in {"hold", "sto"}

\* A non-finite tau_ai is never applied: the tick it arrives, authority is gone.
NonfiniteNeverDrives == [](lastRec = "nonfinite" => auth \in {"hold", "sto"})

\* After any stop, authority returns only through the ramp, and the ramp starts
\* only after SpecFresh consecutive fresh, VALID, non-WARMING records.
NoJumpToFull == [][(auth \in {"hold", "sto"}) => (auth' \in {"hold", "sto", "ramp"})]_vars
RampNeedsFresh == [][(auth # "ramp" /\ auth' = "ramp") => gFresh' >= SpecFresh]_vars

\* A new policy_session (dead worker replaced) never gets authority directly.
NewSessionRecovers == [](lastRec = "newsess" => auth \in {"hold", "sto"})

\* HUMAN_SLOW / PROTECTIVE_STOP: s = 0 or a lost human sensor holds the arm, and
\* PROTECTIVE_STOP is left only after SpecResume consecutive ticks outside the band.
HumanStopHolds == (lastHum \in {"stop", "lost"}) => auth \in {"hold", "sto"}
ProtectiveStopHysteresis == [][(pstop /\ ~pstop') => gClear' >= SpecResume]_vars

\* Liveness: if the environment eventually stays good (fresh records, no humans
\* nearby, good encoders, no latch) and the operator does RESET then ENABLE, the
\* arm eventually gets full authority back and keeps it.
Good == lastRec = "fresh" /\ lastHum = "clear" /\ lastEnc = "ok" /\ lastOp # "latch"
EventuallyFullAgain == (<>[]Good /\ <>[]~estop) => <>[](auth = "full")

\* Vacuity check for EventuallyFullAgain: its premise is satisfiable (TLC must
\* find a behaviour that violates this, i.e. one that is eventually good forever).
PremiseNeverHolds == ~(<>[]Good /\ <>[]~estop)
=============================================================================
