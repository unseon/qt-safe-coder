# UAF comparison with Clang Static Analyzer

This baseline compares both tools on the same 12 small C++17 inputs at commit
[`246cd91`](https://github.com/unseon/qt-safe-coder/commit/246cd91fcff1c795dfebaa485f509da577646556).
The run used Codex Cloud with Debian 13 on x86-64, Clang 19.1.7, Qt 6.8.2
headers, PowerShell 7.5.4, and Lean 4.19.0. Clang Static Analyzer ran with its
default checker set and the same Qt include paths as the Qt Safe Coder frontend.

The [Juliet CWE-416 benchmark](juliet-uaf.md) compares both tools on all
459 cases in the Juliet 1.3 CWE-416 manifest.

## Observed results

🟢 Matches the expected UAF outcome · 🔴 Missed an expected UAF · ⚪ Excluded from scoring.

Dead-store and leak warnings are recorded separately from UAF. For Qt Safe Coder, `FAIL (1)` is a match when the fixture contains a UAF.

| Input | Expected UAF | Clang Static Analyzer | Qt Safe Coder |
| --- | --- | --- | --- |
| `safe.cpp` | No | 🟢 No warning | 🟢 `PASS (0)` |
| `unsafe.cpp` | Yes | 🟢 UAF | 🟢 `FAIL (1)` |
| `unique-ptr-safe.cpp` | No | 🟢 No warning | 🟢 `PASS (0)` |
| `unique-ptr-unsafe.cpp` | Yes | 🟢 UAF | 🟢 `FAIL (1)` |
| `unique-ptr-scope-safe.cpp` | No | 🟢 Dead store | 🟢 `PASS (0)` |
| `unique-ptr-scope-unsafe.cpp` | Yes | 🟢 UAF and dead store | 🟢 `FAIL (1)` |
| `qobject-detach.cpp` | No | 🟢 Potential leak | 🟢 `PASS (0)` |
| `qobject-parent-safe.cpp` | No | 🟢 Potential leak | 🟢 `PASS (0)` |
| `qobject-parent-unsafe.cpp` | Yes | 🔴 UAF missed (potential leak warning) | 🟢 `FAIL (1)` |
| `qobject-reparent-safe.cpp` | No | 🟢 Potential leak | 🟢 `PASS (0)` |
| `qobject-reparent-unsafe.cpp` | Yes | 🔴 UAF missed (potential leak warning) | 🟢 `FAIL (1)` |
| `qobject-deferred.cpp` | Out-of-scope probe | ⚪ No warning | ⚪ `UNKNOWN (2)` |

Qt Safe Coder detected 5 of the 5 labeled UAF fixtures. Clang detected 3 of 5,
with the two misses involving Qt parent ownership. Neither tool reported UAF
on the six safe controls. The deferred-deletion probe is reported separately
from the labeled fixtures. Leak and dead-store warnings are separate
diagnostics. The comparison covers these fixtures and this configuration.

In the direct-parent pair, the unsafe case moves the same member access to
after parent destruction. In the reparenting pair, both cases move the
child subtree, destroy the old parent, and safely access the leaf. The unsafe
case adds a second access after the new parent destroys the subtree.

## Reproduce

Use Bash on Linux with `clang` (including its static analyzer), C++ standard
library headers, Qt 6 development headers, `pkg-config`, `pwsh`, and the
Lean toolchain specified in [lean-toolchain](../lean-toolchain). Run from the
repository root at the benchmark commit. Set `QT_INCLUDE` manually if the
Qt headers are outside the location reported by `pkg-config`.

The commands build the checker, generate the three extra Qt fixtures in a
temporary directory, and save Clang diagnostics and generated IR beside
them. The fixture programs themselves are only analyzed.

```bash
set -euo pipefail

git rev-parse --short HEAD
clang --version
pwsh --version
lean --version
pkg-config --modversion Qt6Core

QT_INCLUDE=${QT_INCLUDE:-$(pkg-config --variable=includedir Qt6Core)}
test -f "$QT_INCLUDE/QtCore/QObject"
lake build

scratch=$(mktemp -d)
printf 'Diagnostics and IR: %s\n' "$scratch"

cat > "$scratch/qobject-parent-safe.cpp" <<'CPP'
#include <QObject>

int main()
{
    auto* parent = new QObject();
    auto* child = new QObject(parent);
    auto* borrowed = child;
    borrowed->parent();
    delete parent;
    return 0;
}
CPP

sed -e 's/^    borrowed->parent();$/    delete parent;/' \
    -e 't swapped' \
    -e 's/^    delete parent;$/    borrowed->parent();/' \
    -e ':swapped' "$scratch/qobject-parent-safe.cpp" > "$scratch/qobject-parent-unsafe.cpp"
sed '/Intentional UAF fixture/d' examples/qobject-reparent-unsafe.cpp > "$scratch/qobject-reparent-safe.cpp"

for source in \
    examples/{safe,unsafe}.cpp \
    examples/unique-ptr-{safe,unsafe,scope-safe,scope-unsafe}.cpp \
    examples/qobject-{detach,reparent-unsafe,deferred}.cpp \
    "$scratch"/qobject-{parent-safe,parent-unsafe,reparent-safe}.cpp; do
    name=${source##*/}
    name=${name%.cpp}
    printf '\n=== %s ===\n' "$name"

    clang --driver-mode=g++ --analyze -std=c++17 \
        -I "$QT_INCLUDE" -I "$QT_INCLUDE/QtCore" \
        -Xanalyzer -analyzer-output=text -o /dev/null "$source" \
        > "$scratch/$name.clang.log" 2>&1
    cat "$scratch/$name.clang.log"

    frontend_args=()
    if [[ $name == qobject-* ]]; then
        frontend_args=(-QtInclude "$QT_INCLUDE")
    fi
    translation_exit=0
    pwsh -NoProfile -File ./Translate-Cpp.ps1 "$source" "${frontend_args[@]}" \
        > "$scratch/$name.ir" || translation_exit=$?
    case "$translation_exit" in
        0) ;;
        2) test "$(cat "$scratch/$name.ir")" = unsupported ;;
        *) printf 'Frontend error: %s\n' "$translation_exit" >&2; exit 1 ;;
    esac

    checker_exit=0
    verdict=$(lake exe qt-safe-coder "$scratch/$name.ir") || checker_exit=$?
    case "$verdict:$checker_exit" in
        PASS:0|FAIL:1|UNKNOWN:2) ;;
        *) printf 'Checker error: %s (%s)\n' "$verdict" "$checker_exit" >&2; exit 1 ;;
    esac
    printf 'Qt Safe Coder: %s (%s), frontend exit %s\n' \
        "$verdict" "$checker_exit" "$translation_exit"
done
```

Clang reports UAF in the diagnostic text as
`Use of memory after it is freed [cplusplus.NewDelete]`. Its process exit
code was 0 on the inputs that emitted warnings as well. Compare the text of
the diagnostics with the table. Qt Safe Coder's verdict and exit code refer
to the translated IR under the [Phase 0 assumptions](phase-0.md).

## Extended comparison with GCC

The follow-up uses six additional fixtures at
[`2b6e008`](https://github.com/unseon/qt-safe-coder/commit/2b6e0087cc2510932206485baf16cd0531a59f32).
It adds move construction, a bounded allocation loop, and a runtime choice of
Qt parent. The run used Debian 13 on x86-64, Clang Static Analyzer 19.1.7 with
its default checkers, GCC 14.2.0 with `-O0 -fanalyzer`, and Qt 6.8.2 headers.

| Input | Expected UAF | Clang Static Analyzer | GCC `-fanalyzer` | Qt Safe Coder |
| --- | --- | --- | --- | --- |
| `unique-ptr-move-safe.cpp` | No | 🟢 No warning | 🟢 No warning | 🟢 `PASS (0)` |
| `unique-ptr-move-unsafe.cpp` | Yes | 🟢 UAF | 🔴 UAF missed (no warning) | 🟢 `FAIL (1)` |
| `unique-ptr-loop-safe.cpp` | No | 🟢 Dead store | 🟢 Uninitialized-value warning | 🟢 `PASS (0)` |
| `unique-ptr-loop-unsafe.cpp` | Yes | 🟢 UAF and dead store | 🔴 UAF missed (uninitialized-value warning) | 🟢 `FAIL (1)` |
| `qobject-choice-safe.cpp` | No | 🟢 Potential leak | 🟢 No warning | 🟢 `PASS (0)` |
| `qobject-choice-unsafe.cpp` | Yes | 🔴 UAF missed (potential leak warning) | 🔴 UAF missed (no warning) | 🟢 `FAIL (1)` |

On these fixtures, Qt Safe Coder detected **3/3** labeled UAFs, Clang detected
**2/3**, and GCC detected **0/3**. All three tools issued no UAF diagnostic on
the three safe controls. GCC emitted
`-Wanalyzer-use-of-uninitialized-value` at the read inside both loop fixtures,
including the safe one. The indicators score UAF only, so an unrelated
warning on a safe control still counts as a match.

In the unsafe Qt example, the child can belong to either of two parents.
Destroying the first parent before accessing the child produces a failing
path if it owns the child and a passing path otherwise. Qt Safe Coder
reported `FAIL (1)` for the combined check. The safe control accesses the
child before either parent is destroyed, so both paths pass.

### Reproduce the extended comparison

Use the same prerequisites as above and add GCC 14.2.0 (`g++`). Run from
the repository root at `2b6e008`. The C++ regression suite regenerates the
IR and checks the individual and combined Qt path verdicts. GCC uses a
compile-only invocation to run its analyzer. The fixture programs are never executed.

```bash
set -euo pipefail

git rev-parse --short HEAD
clang --version
g++ --version
pkg-config --modversion Qt6Core

export QT_INCLUDE=${QT_INCLUDE:-$(pkg-config --variable=includedir Qt6Core)}
test -f "$QT_INCLUDE/QtCore/QObject"
lake build
bash tests/cpp-verdicts.sh

scratch=$(mktemp -d)
printf 'Analyzer logs: %s\n' "$scratch"
for source in examples/{unique-ptr-move,unique-ptr-loop,qobject-choice}-{safe,unsafe}.cpp; do
    name=${source##*/}
    name=${name%.cpp}
    printf '\n=== %s ===\n' "$name"
    clang --driver-mode=g++ --analyze -std=c++17 \
        -I "$QT_INCLUDE" -I "$QT_INCLUDE/QtCore" \
        -Xanalyzer -analyzer-output=text -o /dev/null "$source" \
        > "$scratch/$name.clang.log" 2>&1
    g++ -std=c++17 -O0 -fanalyzer -I "$QT_INCLUDE" -I "$QT_INCLUDE/QtCore" \
        -c "$source" -o "$scratch/$name.o" > "$scratch/$name.gcc.log" 2>&1
    cat "$scratch/$name.clang.log" "$scratch/$name.gcc.log"
done
```

## Container and event probes

The five remaining fixture pairs are exploratory coverage probes. Clang
19.1.7 with default checks and GCC 14.2.0 with `-O0 -fanalyzer` analyzed the
same ten sources with Qt 6.8.2 headers. Each pair includes a safe control and
a potential UAF labeled by the lifetime effect under test.

| Case | API and lifetime rule under test | C++ sources | Clang Static Analyzer | GCC `-fanalyzer` | Qt Safe Coder from source |
| --- | --- | --- | --- | --- | --- |
| Raw pointer erase and parent destruction | **Standard C++ + Qt Core.** `std::vector<QObject*>::erase()` removes the pointer. Destroying the Qt parent ends the child's lifetime. The read moves from before to after parent destruction. | [Safe](../examples/lifetime-comparison/vector-raw-erase-safe.cpp) · [Unsafe](../examples/lifetime-comparison/vector-raw-erase-unsafe.cpp) | 🔴 UAF missed (no warnings) | 🔴 UAF missed (no warnings) | 🟢 Safe `PASS (0)`, unsafe `FAIL (1)` |
| Owning vector element erase | **Standard C++.** `std::vector<std::unique_ptr<int>>::erase()` destroys the removed element's pointee. The safe case borrows the remaining element's pointee. | [Safe](../examples/lifetime-comparison/vector-owning-erase-safe.cpp) · [Unsafe](../examples/lifetime-comparison/vector-owning-erase-unsafe.cpp) | 🔴 UAF missed (no warnings) | 🔴 UAF missed (no warnings) | 🟢 Safe `PASS (0)`, unsafe `FAIL (1)` |
| Vector reserve | **Standard C++.** Reserving the current capacity of a `std::vector<int>` preserves the existing element pointer. Reserving `capacity() + 1` reallocates on normal completion and invalidates that pointer. | [Safe](../examples/lifetime-comparison/vector-reserve-safe.cpp) · [Unsafe](../examples/lifetime-comparison/vector-reserve-unsafe.cpp) | 🔴 UAF missed (no warnings) | 🔴 UAF missed (no warnings) | 🟢 Safe `PASS (0)`, unsafe `FAIL (1)` |
| Deferred deletion | **Qt Core.** `QObject::deleteLater()` schedules destruction. The read moves from before to after `QCoreApplication::sendPostedEvents(..., QEvent::DeferredDelete)`. | [Safe](../examples/lifetime-comparison/deferred-delete-safe.cpp) · [Unsafe](../examples/lifetime-comparison/deferred-delete-unsafe.cpp) | 🔴 UAF missed (no warnings) | 🔴 UAF missed (no warnings) | 🟢 Safe `PASS (0)`, unsafe `FAIL (1)` |
| Queued callback capture | **Qt Core.** A queued `QMetaObject::invokeMethod()` runs on a surviving context after the captured object is destroyed. The safe lambda checks a `QPointer`. The unsafe lambda dereferences a raw pointer. | [Safe](../examples/lifetime-comparison/callback-capture-safe.cpp) · [Unsafe](../examples/lifetime-comparison/callback-capture-unsafe.cpp) | 🔴 UAF missed (no warnings) | 🔴 UAF missed (no warnings) | 🟢 Guarded `PASS (0)`, unguarded `FAIL (1)` |

The set contains two standard C++ pairs, two Qt Core pairs, and one mixed pair.
Clang and GCC reported no UAFs on these five pairs. Qt Safe Coder detected
all five labeled UAFs from the source with the restricted frontend and
returned PASS for all five controls. The source-level runs compare generated
IR with reference IR. These probes have their own fixture set and are
reported separately from the earlier baseline. See the [lowering and
reproduction guide](lifetime-ir-lowering.md) for the AST shapes, supported
forms, and commands for all ten inputs.
