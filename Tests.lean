import QtSafeCoder

open QtSafeCoder

example : check [] = .pass := rfl

example : check [.alloc "p", .alias "q" "p", .read "q", .free "p"] = .pass := rfl

def danglingAlias : Program := [.alloc "p", .alias "q" "p", .free "p", .read "q"]

example : check danglingAlias = .fail := rfl

example : ReachesUAF initial danglingAlias :=
  .later .alloc (.later (.alias rfl) (.later (.free rfl rfl) (.here (.uaf rfl rfl))))

example : check [.alloc "p", .alias "q" "p", .free "q", .read "p"] = .fail := rfl

example : check [.alloc "p", .alias "q" "p", .free "p", .alloc "p", .read "q"] = .fail := rfl

example : check [.alloc "p", .alias "q" "p", .free "p", .alloc "p", .read "p"] = .pass := rfl

example : check [.alloc "p", .alias "q" "p", .alloc "p", .free "q", .read "p"] = .pass := rfl

example : check [.read "unbound"] = .unknown := rfl
example : check [.alloc "p", .free "p", .free "p"] = .unknown := rfl
example : check [.unsupported, .alloc "p", .free "p", .read "p"] = .unknown := rfl

example : check [.alloc "parent", .child "child" "parent", .alias "borrow" "child",
    .read "borrow", .free "parent"] = .pass := rfl

example : check [.alloc "parent", .child "child" "parent", .child "leaf" "child",
    .alias "borrow" "leaf", .free "parent", .read "borrow"] = .fail := rfl

example : check [.alloc "parent", .child "left" "parent", .child "right" "parent",
    .free "left", .read "parent", .read "right", .free "parent"] = .pass := rfl

example : check [.alloc "parent", .free "parent", .child "child" "parent"] = .unknown := rfl

example : check [.alloc "parent", .child "child" "parent", .alias "borrow" "child",
    .alloc "parent", .free "parent", .read "borrow"] = .pass := rfl

#print axioms QtSafeCoder.check_sound

def detachableTree : Program :=
  [.alloc "old", .alloc "new", .child "child" "old", .child "leaf" "child",
    .alias "borrow" "leaf"]

example : check (detachableTree ++ [.setParent "child" none, .free "old",
    .read "borrow", .free "child"]) = .pass := rfl

example : check (detachableTree ++ [.setParent "child" (some "new"), .free "old",
    .read "borrow"]) = .pass := rfl

example : check (detachableTree ++ [.setParent "child" (some "new"), .free "old",
    .read "borrow", .free "new", .read "borrow"]) = .fail := rfl

example : check (detachableTree ++ [.setParent "child" (some "leaf")]) = .unknown := rfl

example : check (detachableTree ++ [.setParent "child" (some "child")]) = .unknown := rfl

example : check (detachableTree ++ [.free "new", .setParent "child" (some "new")]) =
    .unknown := rfl

example : check (detachableTree ++ [.free "old", .setParent "child" none]) = .unknown := rfl

def noFree : Program := [.alloc "p", .alias "q" "p", .read "q"]

example : checkPaths [noFree] = .pass := rfl
example : checkPaths [noFree, danglingAlias] = .fail := rfl
example : checkPaths [danglingAlias, noFree] = .fail := rfl
example : checkPaths [noFree, [.unsupported]] = .unknown := rfl
example : checkPaths [[.unsupported], danglingAlias] = .fail := rfl
example : checkPaths [] = .unknown := rfl

#print axioms QtSafeCoder.checkPaths_sound

def crossingCall : List EffectInstr :=
  [.base (.alloc "p"), .base (.alias "q" "p"), .call "maybeFree" "p", .base (.read "q")]

example : checkEffects [("maybeFree", .mayFree)] crossingCall = .fail := rfl
example : checkEffects [] crossingCall = .unknown := rfl
example : checkEffects [("maybeFree", .preservesLiveness)] crossingCall = .pass := rfl

example : checkEffects [] [.base (.alloc "p"), .base (.alias "q" "p"),
    .mayFree "p", .base (.alloc "p"), .base (.read "q")] = .fail := rfl

example : checkEffects [] [.base (.alloc "p"), .mayFree "p",
    .base (.alloc "p"), .base (.read "p")] = .pass := rfl
