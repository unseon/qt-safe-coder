import QtSafeCoder

open QtSafeCoder

def lineWords (line : String) : List String :=
  let words := ((line.replace "\t" " ").splitOn " ").map String.trim
  words.filter (! ·.isEmpty)

def splitSourceLocation (line : String) : String × Option String :=
  match line.splitOn "\t# source " with
  | [code, source] => (code, some source.trim)
  | _ => (line, none)

def parseLine (line : String) : Option Instr :=
  let (line, _) := splitSourceLocation line
  match lineWords line with
  | [] => none
  | ["alloc", dst] => some (.alloc dst)
  | ["child", dst, parent] => some (.child dst parent)
  | ["set-parent", ptr, parent] => some (.setParent ptr (some parent))
  | ["detach", ptr] => some (.setParent ptr none)
  | ["alias", dst, src] => some (.alias dst src)
  | ["free", ptr] => some (.free ptr)
  | ["read", ptr] => some (.read ptr)
  | ["schedule-delete", ptr] => some (.scheduleDelete ptr)
  | ["deliver-delete", ptr] => some (.deliverDelete ptr)
  | ["queue", name, context, capture] => some (.queue name context capture false)
  | ["queue-guarded", name, context, capture] => some (.queue name context capture true)
  | ["invoke", name] => some (.invoke name)
  | _ => some .unsupported

def parseProgram (contents : String) : Program :=
  (contents.splitOn "\n").filterMap parseLine

def checkPathFile (contents : String) (checkAll : List Program → Verdict := checkPaths) : Verdict :=
  let paths := ((contents.replace "\r\n" "\n").splitOn "\n---\n").map parseProgram
  if paths.any List.isEmpty then .unknown else checkAll paths

def parseAllocationFamily : String → Option AllocationFamily
  | "malloc" => some .malloc
  | "new" => some .scalarNew
  | "new-array" => some .arrayNew
  | _ => none

def parseAllocationLine (line : String) : Option AllocationInstr :=
  let (code, _) := splitSourceLocation line
  match lineWords code with
  | ["alloc-family", dst, family] =>
    some ((parseAllocationFamily family).map (.alloc dst) |>.getD (.base .unsupported))
  | ["alloc-null", dst] => some (.alloc dst .nullValue)
  | ["noop"] => some .noop
  | ["alloc-non-heap", dst] => some (.alloc dst .nonHeap)
  | ["overapproximate"] => some .overapproximate
  | ["offset", dst, src, delta] =>
    some ((delta.toInt?).map (.offset dst src) |>.getD (.base .unsupported))
  | ["unsupported", "nonvirtual-base-delete"] => some (.blocked .invalidBaseDelete)
  | ["release-family", ptr, family] =>
    some ((parseAllocationFamily family).map (.release ptr) |>.getD (.base .unsupported))
  | _ => (parseLine line).map AllocationInstr.base

def describeAllocationUnknown : AllocationUnknown → String
  | .unboundRelease => "U001 release operand has no tracked allocation"
  | .unknownFamily => "U003 allocation family is unknown"
  | .unsupportedInstr => "U004 instruction is outside the allocation-family model"
  | .unresolvedLifetime => "U005 read or alias has no valid lifetime transition"
  | .emptyPath => "U007 IR path contains no instructions"
  | .unconfirmedFinding => "U008 potential defect on a path whose feasibility has not been established"

def allocationDiagnostic (s : AllocationState) (checkOffset checkNull : Bool) : List (Nat × AllocationInstr) →
    Option (Nat × String)
  | [] => none
  | (line, instr) :: rest =>
    match allocationStep s instr with
    | .ok next => allocationDiagnostic next checkOffset checkNull rest
    | .error (.unknown reason) => some (line, describeAllocationUnknown reason)
    | .error .nullDereference => some (line, "CWE-476 null pointer dereference")
    | .error .nonHeapRelease => some (line, "CWE-590 release of non-heap storage")
    | .error .doubleFree => some (line, "CWE-415 double free detected before the requested verdict")
    | .error .invalidBaseDelete =>
      if checkNull then
        some (line, "CWE-404 invalid delete through a base pointer with a nonvirtual destructor blocks the CWE-476 verdict")
      else some (line, "FAIL CWE-404 invalid delete through a base pointer with a nonvirtual destructor")
    | .error .interiorRelease =>
      some (line, "FAIL CWE-761 release of a pointer outside the allocation start")
    | .error .mismatch =>
      if checkOffset then some (line, "FAIL CWE-762 mismatched allocation and deallocation") else none

def checkAllocationFile (contents : String) (checkOffset : Bool := false) (checkNonHeap : Bool := false) (checkNull : Bool := false) : Verdict × List String := Id.run do
  let lines := (contents.splitOn "\n").zipIdx
  let mut paths : List (List (Nat × AllocationInstr)) := []
  let mut path : List (Nat × AllocationInstr) := []
  let mut start := 1
  for (line, index) in lines do
    if line.trim == "---" then
      paths := (if path.isEmpty then [(start, .blocked (.unknown .emptyPath))] else path.reverse) :: paths
      path := []
      start := index + 2
    else if let some instr := parseAllocationLine line then
      path := (index + 1, instr) :: path
  paths := ((if path.isEmpty then [(start, .blocked (.unknown .emptyPath))] else path.reverse) :: paths).reverse
  let verdict := checkAllocationPaths (paths.map (List.map Prod.snd)) checkOffset checkNonHeap checkNull
  let diagnostics := if verdict = .unknown || ((checkNonHeap || checkNull) && verdict = .fail) then
    paths.filterMap fun entries =>
      (allocationDiagnostic {} checkOffset checkNull entries).map fun (line, reason) =>
        s!"{reason} (IR line {line})"
    else []
  return (verdict, diagnostics)

def parseEffectLine (line : String) : Option EffectInstr :=
  match lineWords line with
  | ["may-free", ptr] => some (.mayFree ptr)
  | ["call", callee, ptr] => some (.call callee ptr)
  | _ => (parseLine line).map EffectInstr.base

def parseSummaries (contents : String) : Option CallSummaries :=
  (contents.splitOn "\n").foldlM (init := []) fun entries line => do
    let (name, effect) ← match lineWords line with
      | [] => return entries
      | ["preserve", name] => some (name, CallEffect.preservesLiveness)
      | ["may-free", name] => some (name, CallEffect.mayFree)
      | _ => none
    if (entries.lookup name).isSome then none else some ((name, effect) :: entries)

def checkEffectFile (contents : String) (summaries : CallSummaries) : Verdict :=
  checkEffects summaries ((contents.splitOn "\n").filterMap parseEffectLine)

def report (verdict : Verdict) : IO UInt32 := do
  IO.println verdict.label
  return match verdict with
  | .pass => 0
  | .fail => 1
  | .unknown => 2

structure LocatedInstr where
  instr : Instr
  location : String
  code : String

structure Destruction where
  obj : Nat
  location : String
  ptr : String
  ancestors : Nat → List Nat

def checkExplained (instructions : List LocatedInstr) (s : State)
    (destructions : List Destruction) : Verdict × List String :=
  match instructions with
  | [] => (.pass, [])
  | entry :: rest =>
    match checkStep s entry.instr with
    | .ok next =>
      let destructions := match entry.instr with
        | .free ptr =>
          match s.env ptr with
          | some obj => ⟨obj, entry.location, ptr, s.ancestors⟩ :: destructions
          | none => destructions
        | .deliverDelete ptr =>
          match s.env ptr with
          | some obj => ⟨obj, entry.location, ptr, s.ancestors⟩ :: destructions
          | none => destructions
        | _ => destructions
      checkExplained rest next destructions
    | .error .fail =>
      match entry.instr with
      | .read ptr =>
        let problem := s!"{entry.location}: read through '{ptr}' after the object's lifetime ended"
        let cause := do
          let obj ← s.env ptr
          let event ← destructions.find? (fun (event : Destruction) =>
            event.obj == obj || (event.ancestors obj).contains event.obj)
          let relation := if event.obj == obj then "object" else "owning ancestor"
          some s!"{event.location}: {relation} freed through '{event.ptr}' here"
        (.fail, problem :: cause.toList)
      | _ => (.fail, [s!"{entry.location}: check failed at '{entry.code}'"])
    | .error verdict => (verdict, [s!"{entry.location}: could not check '{entry.code}'"])

def explainFile (path contents : String) : IO UInt32 := do
  let instructions := (contents.splitOn "\n").zipIdx.filterMap fun (line, idx) => do
    let (code, source) := splitSourceLocation line
    let instr ← parseLine line
    let location := (source.filter (! ·.isEmpty)).getD s!"{path}:{idx + 1}"
    some (LocatedInstr.mk instr location code.trim)
  let (verdict, diagnostics) := checkExplained instructions initial []
  for diagnostic in diagnostics do
    IO.eprintln diagnostic
  report verdict

def main (args : List String) : IO UInt32 := do
  match args with
  | [path] => report (check (parseProgram (← IO.FS.readFile path)))
  | ["--explain", path] => explainFile path (← IO.FS.readFile path)
  | ["--paths", path] => report (checkPathFile (← IO.FS.readFile path))
  | ["--double-free", path] => report (checkPathFile (← IO.FS.readFile path) checkDoubleFreePaths)
  | ["--effects", path] => report (checkEffectFile (← IO.FS.readFile path) [])
  | ["--effects", path, summaryPath] =>
    match parseSummaries (← IO.FS.readFile summaryPath) with
    | some summaries => report (checkEffectFile (← IO.FS.readFile path) summaries)
    | none => report .unknown
  | [mode, path] => do
    if mode != "--mismatched-free" && mode != "--interior-free" && mode != "--non-heap-free" && mode != "--null-deref" then
      IO.eprintln s!"Unknown analysis mode: {mode}"
      return 64
    let (verdict, diagnostics) := checkAllocationFile (← IO.FS.readFile path) (mode == "--interior-free") (mode == "--non-heap-free") (mode == "--null-deref")
    for diagnostic in diagnostics do
      IO.eprintln diagnostic
    report verdict
  | _ =>
    IO.eprintln "Usage: qt-safe-coder [--explain | --paths | --double-free | --mismatched-free | --interior-free | --non-heap-free | --null-deref | --effects] <program.ir> [summaries]"
    return 64
