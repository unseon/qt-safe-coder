import QtSafeCoder

open QtSafeCoder

def lineWords (line : String) : List String :=
  let words := ((line.replace "\t" " ").splitOn " ").map String.trim
  words.filter (! ·.isEmpty)

def parseLine (line : String) : Option Instr :=
  match lineWords line with
  | [] => none
  | ["alloc", dst] => some (.alloc dst)
  | ["child", dst, parent] => some (.child dst parent)
  | ["set-parent", ptr, parent] => some (.setParent ptr (some parent))
  | ["detach", ptr] => some (.setParent ptr none)
  | ["alias", dst, src] => some (.alias dst src)
  | ["free", ptr] => some (.free ptr)
  | ["read", ptr] => some (.read ptr)
  | _ => some .unsupported

def parseProgram (contents : String) : Program :=
  (contents.splitOn "\n").filterMap parseLine

def checkPathFile (contents : String) : Verdict :=
  let paths := ((contents.replace "\r\n" "\n").splitOn "\n---\n").map parseProgram
  if paths.any List.isEmpty then .unknown else checkPaths paths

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

def main (args : List String) : IO UInt32 := do
  match args with
  | [path] => report (check (parseProgram (← IO.FS.readFile path)))
  | ["--paths", path] => report (checkPathFile (← IO.FS.readFile path))
  | ["--effects", path] => report (checkEffectFile (← IO.FS.readFile path) [])
  | ["--effects", path, summaryPath] =>
    match parseSummaries (← IO.FS.readFile summaryPath) with
    | some summaries => report (checkEffectFile (← IO.FS.readFile path) summaries)
    | none => report .unknown
  | _ =>
    IO.eprintln "Usage: qt-safe-coder [--paths | --effects] <program.ir> [summaries]"
    return 64
