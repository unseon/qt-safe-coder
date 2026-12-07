namespace QtSafeCoder

inductive Instr where
  | alloc (dst : String)
  | child (dst parent : String)
  | setParent (ptr : String) (parent : Option String)
  | alias (dst src : String)
  | free (ptr : String)
  | read (ptr : String)
  | scheduleDelete (ptr : String)
  | deliverDelete (ptr : String)
  | queue (name context capture : String) (guarded : Bool)
  | invoke (name : String)
  | unsupported
  deriving Repr

abbrev Program := List Instr

structure State where
  env : String → Option Nat
  live : Nat → Bool
  next : Nat
  ancestors : Nat → List Nat
  pendingDelete : Nat → Bool
  callbacks : String → Option (Nat × Nat × Bool)

def initial : State :=
  ⟨fun _ => none, fun _ => false, 0, fun _ => [], fun _ => false, fun _ => none⟩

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

def schedule (s : State) (obj : Nat) : State :=
  { s with pendingDelete := fun id => if id == obj then true else s.pendingDelete id }

def bindCallback (s : State) (name : String) (callback : Option (Nat × Nat × Bool)) : State :=
  { s with callbacks := fun id => if id == name then callback else s.callbacks id }

def callbackSafe (s : State) (context capture : Nat) (guarded : Bool) : Bool :=
  !s.live context || s.live capture || guarded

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
  | scheduleDelete : s.env ptr = some obj → s.live obj = true →
      Step s (.scheduleDelete ptr) (some (schedule s obj))
  | deliverDelete : s.env ptr = some obj → (s.live obj && s.pendingDelete obj) = true →
      Step s (.deliverDelete ptr) (some (destroy s obj))
  | queue : s.env context = some ctx → s.env capture = some obj →
      (s.live ctx && s.live obj && (s.callbacks name).isNone) = true →
      Step s (.queue name context capture guarded) (some (bindCallback s name (some (ctx, obj, guarded))))
  | invoke : s.callbacks name = some (ctx, obj, guarded) →
      callbackSafe s ctx obj guarded = true →
      Step s (.invoke name) (some (bindCallback s name none))
  | callbackUaf : s.callbacks name = some (ctx, obj, guarded) →
      callbackSafe s ctx obj guarded = false →
      Step s (.invoke name) none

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
  | .scheduleDelete ptr =>
    match s.env ptr with
    | some obj => if s.live obj then .ok (schedule s obj) else .error .unknown
    | none => .error .unknown
  | .deliverDelete ptr =>
    match s.env ptr with
    | some obj => if s.live obj && s.pendingDelete obj then .ok (destroy s obj) else .error .unknown
    | none => .error .unknown
  | .queue name context capture guarded =>
    match s.env context, s.env capture with
    | some ctx, some obj =>
      if s.live ctx && s.live obj && (s.callbacks name).isNone then
        .ok (bindCallback s name (some (ctx, obj, guarded)))
      else .error .unknown
    | _, _ => .error .unknown
  | .invoke name =>
    match s.callbacks name with
    | some (ctx, obj, guarded) =>
      if callbackSafe s ctx obj guarded then .ok (bindCallback s name none) else .error .fail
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
    | callbackUaf bound invalid =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [invalid]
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
    | scheduleDelete bound live =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [live]
      exact ih
    | deliverDelete bound pending =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [pending]
      exact ih
    | queue ctx obj ready =>
      unfold checkFrom checkStep
      dsimp only
      rw [ctx, obj]
      dsimp only
      rw [ready]
      exact ih
    | invoke bound safe =>
      unfold checkFrom checkStep
      dsimp only
      rw [bound]
      dsimp only
      rw [safe]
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

/-- A known dead allocation is released after zero or more successful steps. -/
inductive ReachesDoubleFree : State → Program → Prop where
  | here : s.env ptr = some obj → s.live obj = false →
      ReachesDoubleFree s (.free ptr :: rest)
  | later : Step s instr (some next) → ReachesDoubleFree next rest →
      ReachesDoubleFree s (instr :: rest)

def isDeadRelease (s : State) : Instr → Bool
  | .free ptr =>
    match s.env ptr with
    | some obj => !s.live obj
    | none => false
  | _ => false

def checkDoubleFreeFrom (s : State) : Program → Verdict
  | [] => .pass
  | instr :: rest =>
    match checkStep s instr with
    | .ok next => checkDoubleFreeFrom next rest
    | .error _ => if isDeadRelease s instr then .fail else .unknown

def checkDoubleFree (program : Program) : Verdict := checkDoubleFreeFrom initial program

theorem checkStep_of_success (step : Step s instr (some next)) :
    checkStep s instr = .ok next := by
  cases step <;> simp_all [checkStep]

theorem checkDoubleFreeFrom_rejects (fault : ReachesDoubleFree s program) :
    checkDoubleFreeFrom s program = .fail := by
  induction fault with
  | here bound dead => simp [checkDoubleFreeFrom, checkStep, isDeadRelease, bound, dead]
  | later step _ ih => simpa [checkDoubleFreeFrom, checkStep_of_success step] using ih

theorem checkDoubleFree_sound (accepted : checkDoubleFree program = .pass) :
    ¬ ReachesDoubleFree initial program := by
  intro fault
  have rejected := checkDoubleFreeFrom_rejects fault
  change checkDoubleFree program = .fail at rejected
  rw [accepted] at rejected
  cases rejected

def checkDoubleFreePaths (paths : List Program) : Verdict :=
  if paths.any (fun path => decide (checkDoubleFree path = .fail)) then .fail
  else if !paths.isEmpty && paths.all (fun path => decide (checkDoubleFree path = .pass)) then .pass
  else .unknown

theorem checkDoubleFreePaths_sound (accepted : checkDoubleFreePaths paths = .pass)
    (member : path ∈ paths) : ¬ ReachesDoubleFree initial path := by
  unfold checkDoubleFreePaths at accepted
  split at accepted
  · contradiction
  · split at accepted
    · rename_i allPassed
      have passed := (Bool.and_eq_true_iff.mp allPassed).2
      exact checkDoubleFree_sound (of_decide_eq_true ((List.all_eq_true.mp passed) path member))
    · contradiction

inductive AllocationFamily where
  | malloc
  | scalarNew
  | arrayNew
  | nonHeap
  | nullValue
  deriving DecidableEq, Repr

inductive AllocationUnknown where
  | unboundRelease
  | unknownFamily
  | unsupportedInstr
  | unresolvedLifetime
  | emptyPath
  | unconfirmedFinding
  deriving DecidableEq, Repr

inductive AllocationError where
  | mismatch
  | interiorRelease
  | nonHeapRelease
  | nullDereference
  | doubleFree
  | invalidBaseDelete
  | unknown (reason : AllocationUnknown)
  deriving DecidableEq, Repr

def AllocationError.verdict (checkOffset : Bool := false) (checkNonHeap : Bool := false) (checkNull : Bool := false) : AllocationError → Verdict
  | .mismatch => if checkOffset || checkNonHeap || checkNull then .unknown else .fail
  | .interiorRelease => if checkOffset then .fail else .unknown
  | .nullDereference => if checkNull then .fail else .unknown
  | .nonHeapRelease => if checkNonHeap then .fail else .unknown
  | .doubleFree | .invalidBaseDelete | .unknown _ => .unknown

inductive AllocationInstr where
  | alloc (dst : String) (family : AllocationFamily)
  | release (ptr : String) (required : AllocationFamily)
  | offset (dst src : String) (delta : Int)
  | base (instr : Instr)
  | blocked (reason : AllocationError)
  | overapproximate
  | noop

structure AllocationState where
  lifetime : State := initial
  families : Nat → Option AllocationFamily := fun _ => none
  offsets : String → Int := fun _ => 0
  overapproximated : Bool := false

def AllocationState.setOffset (s : AllocationState) (dst : String) (offset : Int) :
    AllocationState :=
  { s with offsets := fun ptr => if ptr == dst then offset else s.offsets ptr }

def AllocationState.allocate (s : AllocationState) (dst : String) (family : AllocationFamily) :
    AllocationState :=
  { s.setOffset dst 0 with
    lifetime := QtSafeCoder.allocate s.lifetime dst
    families := fun obj => if obj = s.lifetime.next then some family else s.families obj }

def AllocationState.finding (s : AllocationState) (error : AllocationError) : AllocationError :=
  if s.overapproximated then .unknown .unconfirmedFinding else error

def allocationStep (s : AllocationState) : AllocationInstr → Except AllocationError AllocationState
  | .alloc dst family => .ok (s.allocate dst family)
  | .offset dst src delta => do
    let some obj := s.lifetime.env src | .error (.unknown .unresolvedLifetime)
    if !s.lifetime.live obj then throw (.unknown .unresolvedLifetime)
    return { s.setOffset dst (s.offsets src + delta) with lifetime := bind s.lifetime dst obj }
  | .release ptr required => do
    let some obj := s.lifetime.env ptr | .error (.unknown .unboundRelease)
    if !s.lifetime.live obj then throw (s.finding .doubleFree)
    let some family := s.families obj | .error (.unknown .unknownFamily)
    if family = .nonHeap then .error (s.finding .nonHeapRelease)
    else if s.offsets ptr ≠ 0 then .error (s.finding .interiorRelease)
    else if family = required then .ok { s with lifetime := destroy s.lifetime obj }
    else .error (s.finding .mismatch)
  | .base instr =>
    let nullRead : Bool := match instr with
      | .read ptr => (s.lifetime.env ptr).any (fun obj => decide (s.families obj = some .nullValue))
      | _ => false
    if nullRead then .error (s.finding .nullDereference)
    else match instr with
    | .alloc _ | .alias _ _ | .read _ =>
      match checkStep s.lifetime instr with
      | .ok next =>
        let updated := match instr with
          | .alloc dst => s.setOffset dst 0
          | .alias dst src => s.setOffset dst (s.offsets src)
          | _ => s
        .ok { updated with lifetime := next }
      | .error _ => .error (.unknown .unresolvedLifetime)
    | _ => .error (.unknown .unsupportedInstr)
  | .blocked (.unknown reason) => .error (.unknown reason)
  | .blocked reason => .error (s.finding reason)
  | .overapproximate => .ok { s with overapproximated := true }
  | .noop => .ok s

def checkAllocationFrom (s : AllocationState) (path : List AllocationInstr)
    (checkOffset : Bool := false) (checkNonHeap : Bool := false) (checkNull : Bool := false) : Verdict :=
  match path with
  | [] => .pass
  | instr :: rest =>
    match allocationStep s instr with
    | .ok next => checkAllocationFrom next rest checkOffset checkNonHeap checkNull
    | .error error => error.verdict checkOffset checkNonHeap checkNull

/-- A release of a live object through an incompatible API after a successful prefix. -/
inductive ReachesAllocationMismatch : AllocationState → List AllocationInstr → Prop where
  | here : s.lifetime.env ptr = some obj → s.lifetime.live obj = true →
      s.families obj = some family → family ≠ .nonHeap → s.offsets ptr = 0 → family ≠ required →
      s.overapproximated = false →
      ReachesAllocationMismatch s (.release ptr required :: rest)
  | later : allocationStep s instr = .ok next → ReachesAllocationMismatch next rest →
      ReachesAllocationMismatch s (instr :: rest)

theorem checkAllocationFrom_rejects (fault : ReachesAllocationMismatch s path) :
    checkAllocationFrom s path = .fail := by
  induction fault with
  | here bound live family heap offset mismatch precise =>
    simp [checkAllocationFrom, allocationStep, AllocationError.verdict, AllocationState.finding,
      bound, live, family, heap, offset, mismatch, precise]
  | later step _ ih => simpa [checkAllocationFrom, step] using ih

inductive ReachesInteriorRelease : AllocationState → List AllocationInstr → Prop where
  | here : s.lifetime.env ptr = some obj → s.lifetime.live obj = true →
      s.families obj = some family → s.offsets ptr ≠ 0 →
      ReachesInteriorRelease s (.release ptr required :: rest)
  | later : allocationStep s instr = .ok next → ReachesInteriorRelease next rest →
      ReachesInteriorRelease s (instr :: rest)

theorem checkInteriorRelease_rejects (fault : ReachesInteriorRelease s path) :
    checkAllocationFrom s path true ≠ .pass := by
  induction fault with
  | here bound live family offset =>
    rename_i obj allocation state ptr required rest
    by_cases heap : allocation = .nonHeap <;> cases precision : state.overapproximated <;>
      simp [checkAllocationFrom, allocationStep, AllocationError.verdict, AllocationState.finding,
        bound, live, family, heap, offset, precision]
  | later step _ ih => simpa [checkAllocationFrom, step] using ih

/-- Release of storage known to have a non-heap origin after a successful prefix. -/
inductive ReachesNonHeapRelease : AllocationState → List AllocationInstr → Prop where
  | here : s.lifetime.env ptr = some obj → s.lifetime.live obj = true →
      s.families obj = some .nonHeap →
      ReachesNonHeapRelease s (.release ptr required :: rest)
  | later : allocationStep s instr = .ok next → ReachesNonHeapRelease next rest →
      ReachesNonHeapRelease s (instr :: rest)

theorem checkNonHeapRelease_sound (accepted : checkAllocationFrom s path false true = .pass) :
    ¬ ReachesNonHeapRelease s path := by
  intro fault
  induction fault with
  | here bound live family =>
    rename_i obj state ptr required rest
    cases precision : state.overapproximated <;>
      simp [checkAllocationFrom, allocationStep, AllocationError.verdict, AllocationState.finding,
        bound, live, family, precision] at accepted
  | later step _ ih => exact ih (by simpa [checkAllocationFrom, step] using accepted)

def checkAllocationPaths (paths : List (List AllocationInstr)) (checkOffset : Bool := false) (checkNonHeap : Bool := false) (checkNull : Bool := false) : Verdict :=
  let results := paths.map fun path => checkAllocationFrom {} path checkOffset checkNonHeap checkNull
  if results.contains .fail then .fail
  else if !results.isEmpty && results.all (· == .pass) then .pass
  else .unknown

theorem checkNonHeapReleasePaths_sound (accepted : checkAllocationPaths paths false true = .pass)
    (member : path ∈ paths) : ¬ ReachesNonHeapRelease {} path := by
  unfold checkAllocationPaths at accepted
  dsimp only at accepted
  split at accepted
  · contradiction
  · split at accepted
    · rename_i allPassed
      have passed := (Bool.and_eq_true_iff.mp allPassed).2
      have tested := (List.all_eq_true.mp passed) _ (List.mem_map.mpr ⟨path, member, rfl⟩)
      have verdict : checkAllocationFrom {} path false true = .pass := by
        cases h : checkAllocationFrom {} path false true <;> simp_all
      exact checkNonHeapRelease_sound verdict
    · contradiction

inductive ReachesNullDereference : AllocationState → List AllocationInstr → Prop where
  | here : s.lifetime.env ptr = some obj → s.families obj = some .nullValue →
      ReachesNullDereference s (.base (.read ptr) :: rest)
  | later : allocationStep s instr = .ok next → ReachesNullDereference next rest →
      ReachesNullDereference s (instr :: rest)

theorem checkNullDereference_sound
    (accepted : checkAllocationFrom s path false false true = .pass) :
    ¬ ReachesNullDereference s path := by
  intro fault
  induction fault with
  | here bound origin =>
    rename_i obj state ptr rest
    cases precision : state.overapproximated <;>
      simp [checkAllocationFrom, allocationStep, AllocationError.verdict, AllocationState.finding,
        bound, origin, precision] at accepted
  | later step _ ih => exact ih (by simpa [checkAllocationFrom, step] using accepted)

theorem checkNullDereferencePaths_sound
    (accepted : checkAllocationPaths paths false false true = .pass)
    (member : path ∈ paths) : ¬ ReachesNullDereference {} path := by
  unfold checkAllocationPaths at accepted
  dsimp only at accepted
  split at accepted
  · contradiction
  · split at accepted
    · rename_i allPassed
      have passed := (Bool.and_eq_true_iff.mp allPassed).2
      have tested := (List.all_eq_true.mp passed) _ (List.mem_map.mpr ⟨path, member, rfl⟩)
      have verdict : checkAllocationFrom {} path false false true = .pass := by
        cases h : checkAllocationFrom {} path false false true <;> simp_all
      exact checkNullDereference_sound verdict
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
