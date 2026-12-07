#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

check_verdict() {
    local example=$1 expected_translation=$2 expected_verdict=$3 expected_exit=$4
    shift 4
    local ir="$scratch/$example.ir" translation_exit=0 verdict_exit=0 verdict

    pwsh -NoProfile -File ./Translate-Cpp.ps1 "examples/$example.cpp" "$@" > "$ir" ||
        translation_exit=$?
    if [[ $translation_exit != "$expected_translation" ]]; then
        printf '%s.cpp: translator exited %s, expected %s\n' \
            "$example" "$translation_exit" "$expected_translation" >&2
        return 1
    fi

    if [[ $expected_translation == 2 ]]; then
        printf 'unsupported\n' | diff -u - "$ir"
    else
        diff -u "examples/$example.ir" "$ir"
    fi

    verdict=$(lake exe qt-safe-coder "$ir") || verdict_exit=$?
    if [[ $verdict != "$expected_verdict" || $verdict_exit != "$expected_exit" ]]; then
        printf '%s.cpp: expected %s (%s), got %s (%s)\n' \
            "$example" "$expected_verdict" "$expected_exit" "$verdict" "$verdict_exit" >&2
        return 1
    fi
    printf '%s.cpp: %s (%s)\n' "$example" "$verdict" "$verdict_exit"
}

check_verdict safe 0 PASS 0
check_verdict unsafe 0 FAIL 1
check_verdict unknown 2 UNKNOWN 2
check_verdict unique-ptr-safe 0 PASS 0
check_verdict unique-ptr-unsafe 0 FAIL 1
check_verdict unique-ptr-custom-deleter 2 UNKNOWN 2
check_verdict unique-ptr-scope-safe 0 PASS 0
check_verdict unique-ptr-scope-unsafe 0 FAIL 1

if [[ -n ${QT_INCLUDE:-} ]]; then
    check_verdict qobject-detach 0 PASS 0 -QtInclude "$QT_INCLUDE"
    check_verdict qobject-reparent-unsafe 0 FAIL 1 -QtInclude "$QT_INCLUDE"
    check_verdict qobject-deferred 2 UNKNOWN 2 -QtInclude "$QT_INCLUDE"

    source=examples/qobject-reparent-unsafe.cpp
    annotated_ir="$scratch/qobject-locations.ir"
    pwsh -NoProfile -File ./Translate-Cpp.ps1 "$source" -QtInclude "$QT_INCLUDE" \
        -SourceLocations > "$annotated_ir"
    exit_code=0
    verdict=$(lake exe qt-safe-coder --explain "$annotated_ir" 2>"$scratch/explanation") ||
        exit_code=$?
    [[ $verdict == FAIL && $exit_code == 1 ]]
    diff -u - "$scratch/explanation" <<'EXPECTED'
examples/qobject-reparent-unsafe.cpp:14: read through 'borrowed' after the object's lifetime ended
examples/qobject-reparent-unsafe.cpp:13: owning ancestor freed through 'replacement' here
EXPECTED
    exit_code=0
    verdict=$(lake exe qt-safe-coder "$annotated_ir" 2>"$scratch/plain") || exit_code=$?
    [[ $verdict == FAIL && $exit_code == 1 && ! -s "$scratch/plain" ]]
fi
