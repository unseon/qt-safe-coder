# UAF comparison with Clang Static Analyzer

This baseline compares both tools on the same 12 small C++17 inputs at commit
[`246cd91`](https://github.com/unseon/qt-safe-coder/commit/246cd91fcff1c795dfebaa485f509da577646556).
The run used Codex Cloud with Debian 13 on x86-64, Clang 19.1.7, Qt 6.8.2
headers, PowerShell 7.5.4, and Lean 4.19.0. Clang Static Analyzer ran with its
default checker set and the same Qt include paths as the Qt Safe Coder frontend.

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
