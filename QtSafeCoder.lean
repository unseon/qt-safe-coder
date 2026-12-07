namespace QtSafeCoder

inductive Instr where
  | alloc (dst : String)
  | child (dst parent : String)
  | setParent (ptr : String) (parent : Option String)
  | alias (dst src : String)
  | free (ptr : String)
  | read (ptr : String)
  | unsupported
  deriving Repr

abbrev Program := List Instr

structure State where
  env : String → Option Nat
  live : Nat → Bool
  next : Nat
  ancestors : Nat → List Nat

def initial : State := ⟨fun _ => none, fun _ => false, 0, fun _ => []⟩

def bind (s : State) (ptr : String) (obj : Nat) : State :=
  { s with env := fun name => if name == ptr then some obj else s.env name }

def setLive (s : State) (obj : Nat) (value : Bool) : State :=
  { s with live := fun id => if id == obj then value else s.live id }

def allocate (s : State) (dst : String) : State :=
  { setLive (bind s dst s.next) s.next true with next := s.next + 1 }

def allocateChild (s : State) (dst : String) (parent : Nat) : State :=
  { allocate s dst with
    ancestors := fun id => if id == s.next then parent :: s.ancestors parent else s.ancestors id }

def destroy (s : State) (obj : Nat) : State :=
  { s with live := fun id => s.live id && !(id == obj || (s.ancestors id).contains obj) }

def resolveParentChain (s : State) : Option String → Option (List Nat)
  | none => some []
  | some ptr => do
    let parent ← s.env ptr
    if s.live parent then some (parent :: s.ancestors parent) else none

def updateParentChain (s : State) (obj : Nat) (chain : List Nat) : State :=
  { s with ancestors := fun id =>
      if id == obj then chain
      else
        let old := s.ancestors id
        if old.contains obj then old.takeWhile (· != obj) ++ (obj :: chain) else old }

/-- Operational rules. A dead-object read has a fault transition; unsupported
    instructions, unbound operands and invalid frees have no transition. -/
inductive Step : State → Instr → Option State → Prop where
  | alloc : Step s (.alloc dst) (some (allocate s dst))
  | child : s.env parent = some obj → s.live obj = true →
      Step s (.child dst parent) (some (allocateChild s dst obj))
  | setParent : s.env ptr = some obj → s.live obj = true →
      resolveParentChain s parent = some chain → chain.contains obj = false →
      Step s (.setParent ptr parent) (some (updateParentChain s obj chain))
  | alias : s.env src = some obj →
      Step s (.alias dst src) (some (bind s dst obj))
  | free : s.env ptr = some obj → s.live obj = true →
      Step s (.free ptr) (some (destroy s obj))
  | read : s.env ptr = some obj → s.live obj = true →
      Step s (.read ptr) (some s)
  | uaf : s.env ptr = some obj → s.live obj = false →
      Step s (.read ptr) none

/-- A UAF is reachable after zero or more successful steps. -/
inductive ReachesUAF : State → Program → Prop where
  | here : Step s instr none → ReachesUAF s (instr :: rest)
  | later : Step s instr (some next) → ReachesUAF next rest →
      ReachesUAF s (instr :: rest)

inductive Verdict where
  | pass
  | fail
  | unknown
  deriving DecidableEq, Repr

def Verdict.label : Verdict → String
  | .pass => "PASS"
  | .fail => "FAIL"
  | .unknown => "UNKNOWN"

def checkStep (s : State) : Instr → Except Verdict State
  | .alloc dst => .ok (allocate s dst)
  | .child dst parent =>
    match s.env parent with
    | some obj => if s.live obj then .ok (allocateChild s dst obj) else .error .unknown
    | none => .error .unknown
  | .setParent ptr parent =>
    match s.env ptr, resolveParentChain s parent with
    | some obj, some chain =>
      if s.live obj && !chain.contains obj then .ok (updateParentChain s obj chain)
      else .error .unknown
    | _, _ => .error .unknown
  | .alias dst src =>
    match s.env src with
    | some obj => .ok (bind s dst obj)
    | none => .error .unknown
  | .free ptr =>
    match s.env ptr with
    | some obj => if s.live obj then .ok (destroy s obj) else .error .unknown
    | none => .error .unknown
  | .read ptr =>
    match s.env ptr with
    | some obj => if s.live obj then .ok s else .error .fail
    | none => .error .unknown
  | .unsupported => .error .unknown

def checkFrom (s : State) : Program → Verdict
  | [] => .pass
  | instr :: rest =>
    match checkStep s instr with
    | .ok next => checkFrom next rest
    | .error verdict => verdict

def check (program : Program) : Verdict := checkFrom initial program

theorem checkFrom_rejects_uaf (fault : ReachesUAF s program) :
    checkFrom s program = .fail := by
  induction fault with
  | here step =>
    cases step with
    | uaf bound dead =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [dead]
      rfl
  | later step _ ih =>
    cases step with
    | alloc => exact ih
    | child bound live =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [live]
      exact ih
    | setParent bound live resolved acyclic =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound, resolved]
      dsimp only
      rw [live, acyclic]
      exact ih
    | alias bound =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      exact ih
    | free bound live =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [live]
      exact ih
    | read bound live =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [live]
      exact ih

theorem check_sound (accepted : check program = .pass) : ¬ ReachesUAF initial program := by
  intro fault
  have rejected := checkFrom_rejects_uaf fault
  change check program = .fail at rejected
  rw [accepted] at rejected
  cases rejected

/-- Each path starts from the same initial state. FAIL takes precedence. -/
def checkPaths (paths : List Program) : Verdict :=
  if paths.any (fun path => decide (check path = .fail)) then .fail
  else if !paths.isEmpty && paths.all (fun path => decide (check path = .pass)) then .pass
  else .unknown

theorem checkPaths_sound (accepted : checkPaths paths = .pass) (member : path ∈ paths) :
    ¬ ReachesUAF initial path := by
  unfold checkPaths at accepted
  split at accepted
  · contradiction
  · split at accepted
    · rename_i allPassed
      have passed := (Bool.and_eq_true_iff.mp allPassed).2
      exact check_sound (of_decide_eq_true ((List.all_eq_true.mp passed) path member))
    · contradiction

inductive CallEffect where
  | preservesLiveness
  | mayFree
  deriving DecidableEq, Repr

inductive EffectInstr where
  | base (instr : Instr)
  | mayFree (ptr : String)
  | call (callee ptr : String)
  deriving Repr

abbrev CallSummaries := List (String × CallEffect)

-- In this checker, a live bit represents definite liveness. A possible
-- free clears the bit for the object, including reads through its aliases.
def checkEffectStep (summaries : CallSummaries) (s : State) :
    EffectInstr → Except Verdict State
  | .base instr => checkStep s instr
  | .mayFree ptr =>
    match s.env ptr with
    | some obj => .ok (destroy s obj)
    | none => .error .unknown
  | .call callee ptr =>
    match summaries.lookup callee, s.env ptr with
    | some .preservesLiveness, some _ => .ok s
    | some .mayFree, some obj => .ok (destroy s obj)
    | _, _ => .error .unknown

def checkEffectsFrom (summaries : CallSummaries) (s : State) : List EffectInstr → Verdict
  | [] => .pass
  | instr :: rest =>
    match checkEffectStep summaries s instr with
    | .ok next => checkEffectsFrom summaries next rest
    | .error verdict => verdict

def checkEffects (summaries : CallSummaries) (program : List EffectInstr) : Verdict :=
  checkEffectsFrom summaries initial program

end QtSafeCoder
