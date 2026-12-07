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

#print axioms QtSafeCoder.check_sound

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
