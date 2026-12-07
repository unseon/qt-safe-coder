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

-- These paths represent a raw pointer erased from a vector, while Qt retains
-- ownership. Erasure changes the container and leaves the pointee's IR binding.
def afterRawErase : Program :=
  [.alloc "parent", .child "object" "parent", .alias "borrow" "object"]

example : check (afterRawErase ++ [.read "borrow", .free "parent"]) = .pass := rfl
example : check (afterRawErase ++ [.free "parent", .read "borrow"]) = .fail := rfl

-- Erasing an owning element destroys its pointee and preserves the other one.
def afterOwningErase : Program :=
  [.alloc "removed", .alloc "remaining", .alias "old" "removed",
    .alias "retained" "remaining", .free "removed"]

example : check (afterOwningErase ++ [.read "old"]) = .fail := rfl
example : check (afterOwningErase ++ [.read "retained"]) = .pass := rfl

def vectorValueBorrow : Program :=
  [.alloc "buffer", .child "element" "buffer", .alias "borrow" "element"]

example : check (vectorValueBorrow ++ [.read "borrow"]) = .pass := rfl
example : check (vectorValueBorrow ++ [.free "buffer", .alloc "buffer",
    .child "element" "buffer", .read "borrow"]) = .fail := rfl
example : check [.alloc "buffer", .child "ownerSlot" "buffer", .alloc "pointee",
    .alias "borrow" "pointee", .free "buffer", .alloc "buffer",
    .child "ownerSlot" "buffer", .read "borrow", .free "pointee"] = .pass := rfl

def scheduledRead : Program := [.alloc "object", .alias "borrow" "object", .scheduleDelete "object"]

example : check (scheduledRead ++ [.read "borrow", .deliverDelete "object"]) = .pass := rfl
example : check (scheduledRead ++ [.deliverDelete "object", .read "borrow"]) = .fail := rfl
example : check [.alloc "object", .deliverDelete "object"] = .unknown := rfl
example : checkPaths [scheduledRead ++ [.read "borrow"],
    scheduledRead ++ [.deliverDelete "object", .read "borrow"]] = .fail := rfl

def queuedRead (guarded : Bool) : Program :=
  [.alloc "ctx", .alloc "capture", .queue "callback" "ctx" "capture" guarded]

example : check (queuedRead false ++ [.invoke "callback"]) = .pass := rfl
example : check (queuedRead false ++ [.free "capture", .invoke "callback"]) = .fail := rfl
example : check (queuedRead true ++ [.free "capture", .invoke "callback"]) = .pass := rfl
example : check (queuedRead false ++ [.free "ctx", .free "capture", .invoke "callback"]) = .pass := rfl
example : check [.invoke "unregistered"] = .unknown := rfl

def crossingCall : List EffectInstr :=
  [.base (.alloc "p"), .base (.alias "q" "p"), .call "maybeFree" "p", .base (.read "q")]

example : checkEffects [("maybeFree", .mayFree)] crossingCall = .fail := rfl
example : checkEffects [] crossingCall = .unknown := rfl
example : checkEffects [("maybeFree", .preservesLiveness)] crossingCall = .pass := rfl

example : checkEffects [] [.base (.alloc "p"), .base (.alias "q" "p"),
    .mayFree "p", .base (.alloc "p"), .base (.read "q")] = .fail := rfl

example : checkEffects [] [.base (.alloc "p"), .mayFree "p",
    .base (.alloc "p"), .base (.read "p")] = .pass := rfl

example : checkDoubleFree [.alloc "p", .alias "q" "p", .free "p", .free "q"] = .fail := rfl
example : checkDoubleFree [.alloc "p", .free "p", .alloc "p", .free "p"] = .pass := rfl
example : checkDoubleFree [.free "unbound"] = .unknown := rfl
example : checkDoubleFree [.alloc "p", .free "p", .read "p"] = .unknown := rfl
example : check [.alloc "p", .free "p", .free "p"] = .unknown := rfl
example : checkDoubleFreePaths [[.free "missing"], [.alloc "p", .free "p", .free "p"]] = .fail := rfl

#print axioms QtSafeCoder.checkDoubleFree_sound
#print axioms QtSafeCoder.checkDoubleFreePaths_sound

example : checkAllocationPaths
    [[.alloc "p" .malloc, .release "p" .malloc,
      .alloc "p" .scalarNew, .release "p" .scalarNew,
      .alloc "p" .arrayNew, .release "p" .arrayNew]] = .pass := rfl

example : checkAllocationPaths
    [[.alloc "p" .arrayNew, .base (.alias "q" "p"), .alloc "p" .scalarNew,
      .release "q" .scalarNew]] = .fail := rfl

example : checkAllocationPaths
    [[.base (.alloc "p"), .release "p" .malloc]] = .unknown := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .release "p" .malloc, .release "p" .scalarNew]] = .unknown := rfl

example : checkAllocationPaths
    [[.base .unsupported], [.alloc "p" .scalarNew, .release "p" .malloc]] = .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .release "p" .scalarNew, .base .unsupported]] = .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .release "p" .malloc, .base .unsupported]] = .unknown := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .offset "q" "p" 1, .release "q" .malloc]] true = .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .offset "q" "p" 1, .base (.alias "r" "q"),
      .offset "r" "r" (-1), .release "r" .malloc]] true = .pass := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .offset "q" "p" 1, .release "p" .malloc]] true = .pass := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .offset "q" "p" 1, .release "q" .malloc]] = .unknown := rfl

#print axioms QtSafeCoder.checkInteriorRelease_rejects

example : checkAllocationPaths
    [[.alloc "p" .malloc, .overapproximate, .offset "q" "p" 1, .release "q" .malloc]] true =
      .unknown := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .overapproximate, .release "p" .malloc]] true = .pass := rfl

example : checkAllocationPaths
    [[.alloc "p" .malloc, .offset "q" "p" 1, .release "q" .malloc, .overapproximate]] true =
      .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .scalarNew, .release "p" .scalarNew]] false true = .pass := rfl

example : checkAllocationPaths
    [[.alloc "p" .nonHeap, .base (.alias "q" "p"), .release "q" .malloc]] false true = .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .nonHeap, .offset "q" "p" 1, .release "q" .arrayNew]] false true = .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .nonHeap, .overapproximate, .release "p" .scalarNew]] false true = .unknown := rfl

example : checkAllocationPaths
    [[.base (.alloc "p"), .release "p" .malloc]] false true = .unknown := rfl

#print axioms QtSafeCoder.checkNonHeapRelease_sound
#print axioms QtSafeCoder.checkNonHeapReleasePaths_sound

example : checkAllocationPaths
    [[.alloc "p" .nullValue, .base (.alias "q" "p"), .base (.read "q")]]
    false false true = .fail := rfl

example : checkAllocationPaths
    [[.alloc "p" .nullValue, .alloc "p" .malloc, .base (.read "p")]]
    false false true = .pass := rfl

example : checkAllocationPaths
    [[.base (.read "unknown")]] false false true = .unknown := rfl

example : checkAllocationPaths
    [[.noop], [.alloc "p" .nullValue, .overapproximate, .base (.read "p")]]
    false false true = .unknown := rfl

#print axioms QtSafeCoder.checkNullDereferencePaths_sound
