#!/usr/bin/env python3
"""Compare Clang Static Analyzer UAF warnings with a Juliet coverage sweep."""

import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess


UAF_WARNING = re.compile(
    r": warning: Use of memory after it is freed \[(?:cplusplus\.NewDelete|unix\.Malloc)\]$"
)


def analyze(args, row):
    sources = args.suite / "testcases/CWE416_Use_After_Free"
    entry = row["entry"]
    omit = "-DOMITBAD" if entry == "good" else "-DOMITGOOD"
    files = row["files"].split(";")
    namespace = Path(files[0]).stem
    if (len(files) == 2 and files[0].endswith("_bad.cpp")
            and files[1] == f"{files[0].removesuffix('_bad.cpp')}_good1.cpp"):
        namespace = namespace.removesuffix("_bad")
        files = [files[1] if entry == "good" else files[0]]
    elif args.entry_only and len(files) > 1:
        namespace = namespace.removesuffix("a")
        if not args.join_companions:
            files = files[:1]
    selector = ""
    if args.entry_only:
        selector = f"{namespace}_{entry}" if files[0].endswith(".c") else f"{namespace}::{entry}()"
    status = "NO"
    messages = []
    source_groups = [files] if args.join_companions else [[file] for file in files]
    for group in source_groups:
        file = group[0]
        language = ["-x", "c", "-std=c17"] if file.endswith(".c") else ["-std=c++17"]
        source_arg = str(sources / file)
        wrapper = None
        if args.include_support or len(group) > 1:
            wrapper = "".join(f"#include {json.dumps(str(sources / name))}\n" for name in group)
            if args.include_support:
                # io.c reserves these empty symbols to catch linkage mistakes.
                # Keep them distinct from file-local test functions in a joined TU.
                placeholders = [f"{prefix}{i}" for prefix in ("good", "bad") for i in range(1, 10)]
                wrapper += "".join(f"#define {name} juliet_support_{name}\n" for name in placeholders)
                wrapper += f"#include {json.dumps(str(args.suite / 'testcasesupport/io.c'))}\n"
                wrapper += "".join(f"#undef {name}\n" for name in placeholders)
            source_arg = "-"
            if not file.endswith(".c"):
                language = ["-x", "c++", "-std=c++17"]
        analysis_flags = ["-DINCLUDEMAIN"] if not selector else [
            "-Xclang", "-analyze-function", "-Xclang", selector,
            "-Xclang", "-analyzer-display-progress", "-Xclang", "-analyzer-output=text",
        ]
        if wrapper is not None:
            analysis_flags += ["-Xclang", "-analyzer-opt-analyze-headers"]
        try:
            result = subprocess.run(
                [args.clang, "--analyze", *language, "-I", str(args.suite / "testcasesupport"),
                 *analysis_flags, omit, "-fno-color-diagnostics", "-o", "/dev/null",
                 source_arg],
                input=wrapper, capture_output=True, text=True, timeout=60,
            )
            if result.returncode:
                status = "ERROR"
            if selector and not any(line.startswith("ANALYZE (Path,") and f" {selector} :" in line
                                    for line in result.stderr.splitlines()):
                status = "ERROR"
                messages.append(f"Clang did not analyze {selector}")
            messages.append(result.stderr)
        except subprocess.TimeoutExpired:
            status = "ERROR"
            messages.append(f"{file}: Clang analysis exceeded the time limit")
    diagnostics = "\n".join(messages)

    warnings = [line for line in diagnostics.splitlines() if ": warning:" in line]
    uaf_count = sum(bool(UAF_WARNING.search(line)) for line in warnings)
    if status != "ERROR" and uaf_count:
        status = "YES"
    if status != "ERROR":
        diagnostics = "\n".join(warnings)
    return {
        "file": row["files"],
        **({"case_form": row["case_form"]} if args.all_cases else {}),
        **({"selected_function": selector} if args.entry_only else {}),
        "entry": entry,
        "qt_safe_coder": row["result"],
        "clang_uaf": status,
        "clang_warnings": len(warnings),
        "clang_uaf_warnings": uaf_count,
        "clang_diagnostics": diagnostics.strip().replace(f"{sources}/", ""),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path, help="the extracted Juliet C directory")
    parser.add_argument("coverage", type=Path, help="TSV produced by juliet_coverage.py")
    parser.add_argument("output", type=Path, help="comparison TSV output path")
    parser.add_argument("--clang", default="clang++")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--all-cases", action="store_true",
                        help="include C and analyze each file of multi-file cases independently")
    parser.add_argument("--entry-only", action="store_true",
                        help="start at the selected good or bad function in its defining file")
    parser.add_argument("--include-support", action="store_true",
                        help="make the original Juliet support implementation visible")
    parser.add_argument("--join-companions", action="store_true",
                        help="analyze companion sources together in one temporary translation unit")
    args = parser.parse_args()
    args.suite = args.suite.resolve()
    if args.include_support and not (args.suite / "testcasesupport/io.c").is_file():
        parser.error("Juliet support implementation io.c is missing")

    with args.coverage.open(newline="") as source:
        rows = [row for row in csv.DictReader(source, delimiter="\t")
                if args.all_cases or row["case_form"] == "single-C++"]
    if not rows:
        parser.error("coverage TSV has no single-file C++ entries")

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda row: analyze(args, row), rows))
    with args.output.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=results[0], delimiter="\t",
                                lineterminator="\n", quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(results)

    counts = Counter((row["entry"], row["clang_uaf"]) for row in results)
    for (entry, status), count in sorted(counts.items()):
        print(f"{entry} {status} {count}")
    return int(any(row["clang_uaf"] == "ERROR" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
