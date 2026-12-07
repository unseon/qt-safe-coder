#!/usr/bin/env python3
"""Compare default Clang Static Analyzer UAF warnings with a Juliet coverage sweep."""

import argparse
import csv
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
    try:
        result = subprocess.run(
            [args.clang, "--analyze", "-std=c++17", "-I", str(args.suite / "testcasesupport"),
             "-DINCLUDEMAIN", omit, "-fno-color-diagnostics", "-o", "/dev/null",
             str(sources / row["files"])],
            capture_output=True, text=True, timeout=60,
        )
        status = "ERROR" if result.returncode else "NO"
        diagnostics = result.stderr
    except subprocess.TimeoutExpired:
        status = "ERROR"
        diagnostics = "Clang analysis exceeded the time limit"

    warnings = [line for line in diagnostics.splitlines() if ": warning:" in line]
    uaf_count = sum(bool(UAF_WARNING.search(line)) for line in warnings)
    if status != "ERROR" and uaf_count:
        status = "YES"
    if status != "ERROR":
        diagnostics = "\n".join(warnings)
    return {
        "file": row["files"],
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
    args = parser.parse_args()
    args.suite = args.suite.resolve()

    with args.coverage.open(newline="") as source:
        rows = [row for row in csv.DictReader(source, delimiter="\t")
                if row["case_form"] == "single-C++"]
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
