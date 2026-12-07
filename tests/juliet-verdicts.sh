#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 ]]; then
    printf 'Usage: %s <Juliet C directory>\n' "$0" >&2
    exit 64
fi
suite=$(cd "$1" && pwd)
cd "$(dirname "${BASH_SOURCE[0]}")/.."
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

for pattern in new_delete_int new_delete_array_int; do
    for variant in 01 02 03; do
        name="CWE416_Use_After_Free__${pattern}_${variant}"
        source="$suite/testcases/CWE416_Use_After_Free/$name.cpp"
        for entry in good bad; do
            ir="$scratch/$name-$entry.ir"
            python3 tools/juliet_to_ir.py "$source" --support "$suite/testcasesupport" \
                --entry "$entry" > "$ir"
            code=0
            verdict=$(lake exe qt-safe-coder "$ir") || code=$?
            case "$entry:$verdict:$code" in
                good:PASS:0|bad:FAIL:1) ;;
                *)
                    printf '%s %s: unexpected %s (%s)\n' "$name" "$entry" "$verdict" "$code" >&2
                    exit 1 ;;
            esac
            printf '%s %s: %s (%s)\n' "$name" "$entry" "$verdict" "$code"
        done
    done
done
