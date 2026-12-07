#!/usr/bin/env python3
"""Report supported and conclusive entries in the official Juliet CWE-416 manifest."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree


REPO = Path(__file__).resolve().parents[1]
TEST_DIR = "CWE416_Use_After_Free"


def read_cases(suite):
    manifest = ElementTree.parse(suite / "manifest.xml")
    return sorted(tuple(file.attrib["path"] for file in case.findall("file"))
                  for case in manifest.findall("testcase")
                  if any(file.get("path", "").startswith(TEST_DIR)
                         for file in case.findall("file")))


def evaluate(args, scratch, case, entry):
    source_name = case[0]
    form = "multi-file" if len(case) > 1 else (
        "single-C++" if source_name.endswith(".cpp") else "single-C")
    directory = args.suite / "testcases" / TEST_DIR
    source = directory / source_name
    companions = []
    if form == "multi-file":
        match = re.fullmatch(r"(.+_6[234])a\.(c|cpp)", source_name)
        expected_companion = f"{match[1]}b.{match[2]}" if match else None
        if source_name.endswith("_bad.cpp"):
            expected_companion = f"{source_name.removesuffix('_bad.cpp')}_good1.cpp"
        if len(case) != 2 or case[1] != expected_companion:
            return (";".join(case), form, entry, "UNSUPPORTED", "requires a supported pair of translation units")
        companions = ["--companion", str(directory / case[1])]
    try:
        translated = subprocess.run(
            [sys.executable, str(REPO / "tools/juliet_to_ir.py"), str(source),
             "--support", str(args.suite / "testcasesupport"), "--entry", entry,
             "--clang", args.clang, *companions], capture_output=True, text=True, timeout=40,
        )
        detail = translated.stderr.strip().splitlines()
        if translated.returncode == 2 and translated.stdout.strip() == "unsupported":
            status = "COMPILER_ERROR" if "returned non-zero exit status" in translated.stderr else "UNKNOWN"
            return (";".join(case), form, entry, status, detail[-1] if detail else "")
        if translated.returncode or not translated.stdout.strip():
            return (";".join(case), form, entry, "ERROR", detail[-1] if detail else "empty translation")
        ir = scratch / f"{source_name}.{entry}.ir"
        ir.write_text(translated.stdout)
        result = subprocess.run(
            [str(REPO / ".lake/build/bin/qt-safe-coder"), "--paths", str(ir)],
            capture_output=True, text=True, timeout=15,
        )
        verdict = result.stdout.strip()
        if (verdict, result.returncode) in (("PASS", 0), ("FAIL", 1), ("UNKNOWN", 2)):
            return (";".join(case), form, entry, verdict, "")
        return (";".join(case), form, entry, "ERROR", result.stderr.strip())
    except subprocess.TimeoutExpired:
        return (";".join(case), form, entry, "TIMEOUT", "analysis exceeded the time limit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path, help="the extracted Juliet C directory")
    parser.add_argument("output", type=Path, help="TSV output path")
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    args.suite = args.suite.resolve()
    cases = read_cases(args.suite)
    expected = {"good": "PASS", "bad": "FAIL"}
    tasks = [(case, entry) for case in cases for entry in expected]
    results = Counter()
    by_case = {}
    with TemporaryDirectory(prefix="juliet-coverage-") as temporary, \
            ThreadPoolExecutor(max_workers=args.jobs) as pool, args.output.open("w", newline="") as output:
        scratch = Path(temporary)
        writer = csv.writer(output, delimiter="\t")
        writer.writerow(("files", "case_form", "entry", "result", "detail"))
        for i, row in enumerate(pool.map(lambda t: evaluate(args, scratch, *t), tasks), 1):
            writer.writerow(row)
            name, form, entry, result, _ = row
            results[form, result] += 1
            by_case.setdefault(name, {})[entry] = result
            if i % 100 == 0:
                output.flush()
                print(f"{i} entry points classified", flush=True)
    conclusive = sum(pair == expected for pair in by_case.values())
    wrong = sum(result in {"PASS", "FAIL"} and result != expected[entry]
                for entries in by_case.values() for entry, result in entries.items())
    for (form, result), count in sorted(results.items()):
        print(form, result, count)
    print(f"Correct complete pairs: {conclusive}/{len(cases)}. Wrong verdicts: {wrong}.")
    return int(bool(wrong or any(status in {"ERROR", "COMPILER_ERROR", "TIMEOUT"}
                                 for _, status in results)))


if __name__ == "__main__":
    sys.exit(main())
