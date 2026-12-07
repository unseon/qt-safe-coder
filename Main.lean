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

def main (args : List String) : IO UInt32 := do
  match args with
  | [path] =>
    let contents ← IO.FS.readFile path
    let program := (contents.splitOn "\n").filterMap parseLine
    let verdict := check program
    IO.println verdict.label
    return match verdict with
    | .pass => 0
    | .fail => 1
    | .unknown => 2
  | _ =>
    IO.eprintln "Usage: qt-safe-coder <program.ir>"
    return 64
