#!/usr/bin/env python3
"""Report supported and conclusive entries in the official Juliet manifest."""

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
TEST_DIRS = {
    "415": "CWE415_Double_Free",
    "416": "CWE416_Use_After_Free",
    "476": "CWE476_NULL_Pointer_Dereference",
    "590": "CWE590_Free_Memory_Not_on_Heap",
    "761": "CWE761_Free_Pointer_Not_at_Start_of_Buffer",
    "762": "CWE762_Mismatched_Memory_Management_Routines",
}
CHECKER_MODES = {"415": "--double-free", "416": "--paths", "476": "--null-deref", "590": "--non-heap-free", "761": "--interior-free", "762": "--mismatched-free"}


def read_cases(suite, cwe="416"):
    manifest = ElementTree.parse(suite / "manifest.xml")
    return sorted(tuple(file.attrib["path"] for file in case.findall("file"))
                  for case in manifest.findall("testcase")
                  if any(file.get("path", "").startswith(TEST_DIRS[cwe])
                         for file in case.findall("file")))


def evaluate(args, scratch, case, entry):
    files = tuple(file for file in case if not file.endswith(".h"))
    if not files:
        return (";".join(case), "multi-file", entry, "UNSUPPORTED", "no translation unit in the case")
    variants = "1234" if args.cwe in ("476", "590", "761", "762") else "134"
    class_source = rf"(.+_8[{variants}])a\.cpp"
    source_name = next((file for file in files if re.fullmatch(class_source, file)), files[0])
    class_group = re.fullmatch(class_source, source_name)
    form = "multi-file" if len(case) > 1 else (
        "single-C++" if source_name.endswith(".cpp") else "single-C")
    source = args.sources.get(source_name)
    companions = []
    if form == "multi-file":
        match = re.fullmatch(r"(.+_(?:22|5[1-4]|6[1-8]|7[2-4]))a\.(c|cpp)", source_name)
        expected = tuple(f"{match[1]}{suffix}.{match[2]}" for suffix in "bcde"[:len(case) - 1]) if match else ()
        if class_group:
            class_members = ("bad", "goodB2G", "goodG2B") if len(files) == 4 else ("bad", "goodB2G")
            expected = tuple(f"{class_group[1]}_{suffix}.cpp" for suffix in class_members)
        elif source_name.endswith("_bad.cpp"):
            expected = (f"{source_name.removesuffix('_bad.cpp')}_good1.cpp",)
        if (set(files) != {source_name, *expected}
                or (class_group and f"{class_group[1]}.h" not in case)
                or (not class_group and files != case)):
            return (";".join(case), form, entry, "UNSUPPORTED", "requires supported companion translation units")
        if any(name not in args.sources for name in expected):
            return (";".join(case), form, entry, "UNSUPPORTED", "companion is absent from the archive")
        for name in expected:
            companions += ["--companion", str(args.sources[name])]
    if source is None:
        return (";".join(case), form, entry, "UNSUPPORTED", "source is absent from the archive")
    lowering_flags = {"476": ["--null-deref"], "590": ["--storage-origin"], "761": ["--pointer-offsets"], "762": ["--allocation-family"]}.get(args.cwe, [])
    try:
        translated = subprocess.run(
            [sys.executable, str(REPO / "tools/juliet_to_ir.py"), str(source),
             "--support", str(args.suite / "testcasesupport"), "--entry", entry,
             "--clang", args.clang, *lowering_flags, *companions], capture_output=True, text=True, timeout=40,
        )
        detail = translated.stderr.strip().splitlines()
        if translated.returncode == 2 and translated.stdout.strip() == "unsupported":
            status = "COMPILER_ERROR" if "returned non-zero exit status" in translated.stderr else "UNKNOWN"
            message = detail[-1] if detail else ""
            if args.cwe in ("476", "590", "761", "762") and status == "UNKNOWN":
                message = f"U100 source could not be lowered: {message}"
            return (";".join(case), form, entry, status, message)
        if translated.returncode or not translated.stdout.strip():
            return (";".join(case), form, entry, "ERROR", detail[-1] if detail else "empty translation")
        ir = scratch / f"{source_name}.{entry}.ir"
        ir.write_text(translated.stdout)
        result = subprocess.run(
            [str(REPO / ".lake/build/bin/qt-safe-coder"),
             CHECKER_MODES[args.cwe], str(ir)],
            capture_output=True, text=True, timeout=15,
        )
        verdict = result.stdout.strip()
        if (verdict, result.returncode) in (("PASS", 0), ("FAIL", 1), ("UNKNOWN", 2)):
            detail = result.stderr.strip() if verdict == "UNKNOWN" or args.cwe == "476" else ""
            return (";".join(case), form, entry, verdict, detail)
        return (";".join(case), form, entry, "ERROR", result.stderr.strip())
    except subprocess.TimeoutExpired:
        return (";".join(case), form, entry, "TIMEOUT", "analysis exceeded the time limit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", type=Path, help="the extracted Juliet C directory")
    parser.add_argument("output", type=Path, help="TSV output path")
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--cwe", choices=TEST_DIRS, default="416")
    parser.add_argument("--single-file-variant", type=int, metavar="N",
                        help="measure only single-file cases ending in variant N")
    args = parser.parse_args()
    args.suite = args.suite.resolve()
    cases = read_cases(args.suite, args.cwe)
    if args.single_file_variant is not None:
        suffix = re.compile(rf"_{args.single_file_variant:02d}\.(?:c|cpp)$")
        cases = [case for case in cases if len(case) == 1 and suffix.search(case[0])]
    if not cases:
        parser.error("no manifest cases match the selection")
    args.sources = {}
    for path in (args.suite / "testcases" / TEST_DIRS[args.cwe]).rglob("*"):
        if path.name.startswith(TEST_DIRS[args.cwe]) and path.suffix in (".c", ".cpp"):
            if path.name in args.sources:
                parser.error(f"duplicate source filename: {path.name}")
            args.sources[path.name] = path
    if not args.sources:
        parser.error(f"no sources found under testcases/{TEST_DIRS[args.cwe]}")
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
