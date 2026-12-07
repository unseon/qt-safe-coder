import QtSafeCoder

open QtSafeCoder

def parseLine (line : String) : Option Instr :=
  let words := ((line.replace "\t" " ").splitOn " ").map String.trim
  match words.filter (! ·.isEmpty) with
  | [] => none
  | ["alloc", dst] => some (.alloc dst)
  | ["alias", dst, src] => some (.alias dst src)
  | ["free", ptr] => some (.free ptr)
  | ["read", ptr] => some (.read ptr)
  | _ => some .unsupported

def parseProgram (contents : String) : Program :=
  (contents.splitOn "\n").filterMap parseLine

def checkPathFile (contents : String) : Verdict :=
  let paths := ((contents.replace "\r\n" "\n").splitOn "\n---\n").map parseProgram
  if paths.any List.isEmpty then .unknown else checkPaths paths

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
  | _ =>
    IO.eprintln "Usage: qt-safe-coder [--paths] <program.ir>"
    return 64
