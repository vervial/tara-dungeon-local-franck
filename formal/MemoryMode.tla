---- MODULE MemoryMode ----
(***************************************************************************)
(* State machine of one trial's memory lifecycle under the four MemoryMode  *)
(* arms from docs/memory.md WP3 and the post_episode_reflection toggle.     *)
(* Checks that each arm keeps its documented configuration (ledger, L0/L1   *)
(* index, query_history tool, notes.md, and post-episode reflection)        *)
(* consistent through reflective/non-reflective episode ends, reflection,   *)
(* episode advance, completion, and checkpoint recovery.                    *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANT MaxEpisodes

Modes == {"stateless", "raw_log", "ledger_only", "ledger_plus_notes"}
Phases == {"running", "ended", "between", "done"}
Endings == {"none", "reflective", "non_reflective"}

\* Arm configuration, the single source of truth the runner must honor.
LedgerOn(m) == m # "stateless"
IndexOn(m)  == m \in {"ledger_only", "ledger_plus_notes"}
NotesOn(m)  == m = "ledger_plus_notes"

VARIABLES mode, reflectEnabled, episode, phase, ending,
          ledgerOn,      \* TrialLedger exists and query_history is registered
          indexOn,       \* L0 discoveries and L1 episode index rendered into context
          notesCarried,  \* notes.md visible and carried across episodes
          reflected      \* set of episode numbers that ran reflect_async

vars == <<mode, reflectEnabled, episode, phase, ending,
          ledgerOn, indexOn, notesCarried, reflected>>

TypeOK ==
    /\ mode \in Modes
    /\ reflectEnabled \in BOOLEAN
    /\ episode \in 1..MaxEpisodes
    /\ phase \in Phases
    /\ ending \in Endings
    /\ ledgerOn \in BOOLEAN
    /\ indexOn \in BOOLEAN
    /\ notesCarried \in BOOLEAN
    /\ reflected \subseteq 1..MaxEpisodes

Init ==
    /\ mode \in Modes
    /\ reflectEnabled \in BOOLEAN
    /\ episode = 1
    /\ phase = "running"
    /\ ending = "none"
    /\ ledgerOn = LedgerOn(mode)
    /\ indexOn = IndexOn(mode)
    /\ notesCarried = NotesOn(mode)
    /\ reflected = {}

\* Reflective ending: won, dead, or budget_exhausted.
EndReflectiveEpisode ==
    /\ phase = "running"
    /\ phase' = "ended"
    /\ ending' = "reflective"
    /\ UNCHANGED <<mode, reflectEnabled, episode, ledgerOn, indexOn, notesCarried, reflected>>

\* Non-reflective ending: quit, active_episode_stopped, or technical_failure.
EndNonReflectiveEpisode ==
    /\ phase = "running"
    /\ phase' = "ended"
    /\ ending' = "non_reflective"
    /\ UNCHANGED <<mode, reflectEnabled, episode, ledgerOn, indexOn, notesCarried, reflected>>

\* Post-episode reflection runs only when notes are carried, reflection is
\* enabled, and the episode ended in a reflective status.
Reflect ==
    /\ phase = "ended"
    /\ ending = "reflective"
    /\ NotesOn(mode)
    /\ reflectEnabled
    /\ reflected' = reflected \cup {episode}
    /\ phase' = "between"
    /\ ending' = "none"
    /\ UNCHANGED <<mode, reflectEnabled, episode, ledgerOn, indexOn, notesCarried>>

SkipReflection ==
    /\ phase = "ended"
    /\ (~NotesOn(mode) \/ ~reflectEnabled \/ ending = "non_reflective")
    /\ phase' = "between"
    /\ ending' = "none"
    /\ UNCHANGED <<mode, reflectEnabled, episode, ledgerOn, indexOn, notesCarried, reflected>>

NextEpisode ==
    /\ phase = "between"
    /\ episode < MaxEpisodes
    /\ episode' = episode + 1
    /\ phase' = "running"
    /\ UNCHANGED <<mode, reflectEnabled, ending, ledgerOn, indexOn, notesCarried, reflected>>

Finish ==
    /\ phase = "between"
    /\ episode = MaxEpisodes
    /\ phase' = "done"
    /\ UNCHANGED <<mode, reflectEnabled, episode, ending, ledgerOn, indexOn, notesCarried, reflected>>

\* Recovery rebuilds the ledger from the journal and resumes an active or
\* interrupted trial; it must not change the arm or reflection configuration.
Recover ==
    /\ phase \in {"running", "ended", "between"}
    /\ UNCHANGED vars

\* A finished trial stays finished; the self-loop keeps terminal states deadlock-free.
Terminate ==
    /\ phase = "done"
    /\ UNCHANGED vars

Next ==
    \/ EndReflectiveEpisode
    \/ EndNonReflectiveEpisode
    \/ Reflect
    \/ SkipReflection
    \/ NextEpisode
    \/ Finish
    \/ Recover
    \/ Terminate

\* Safety invariants the implementation must satisfy.
ArmConsistency ==
    /\ ledgerOn = LedgerOn(mode)          \* query_history iff the arm has a ledger
    /\ indexOn = IndexOn(mode)            \* L0/L1 rendering only in ledger arms with index
    /\ indexOn => ledgerOn                \* no L0/L1 without a ledger
    /\ notesCarried = NotesOn(mode)       \* notes.md only in the notes arm

ReflectionConsistency ==
    /\ reflected \subseteq 1..episode
    /\ (reflected # {}) => (NotesOn(mode) /\ reflectEnabled)
    /\ (~NotesOn(mode) \/ ~reflectEnabled) => (reflected = {})
    /\ (phase = "ended" /\ ending = "non_reflective") => episode \notin reflected

DefaultArm ==
    /\ LedgerOn("ledger_plus_notes")
    /\ IndexOn("ledger_plus_notes")
    /\ NotesOn("ledger_plus_notes")

Spec == Init /\ [][Next]_vars
====
