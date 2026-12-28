#!/usr/bin/env python3
"""File-size budget lint (Refactor Phase 0 guardrail).

Budget for hand-written source files: at most 100 KB and at most 2,500
lines, whichever comes first. Warning threshold: 60 KB or 1,500 lines.

Ratchet: files already over budget are listed in
``scripts/file_size_exemptions.txt`` with the size and line count they had
when the lint was introduced. A listed file may shrink but never grow
past its recorded numbers. An unlisted file may never exceed the budget.

Usage:
    python scripts/check_file_sizes.py            # enforce (CI mode)
    python scripts/check_file_sizes.py --report   # report only, exit 0
    python scripts/check_file_sizes.py --write-exemptions
        # regenerate the exemptions file from the current tree

Generated files, fixtures and vendored assets are exempt only when listed
by path in the exemptions file with the marker GENERATED.
"""
import os
import sys

BUDGET_BYTES = 100 * 1024
BUDGET_LINES = 2500
WARN_BYTES = 60 * 1024
WARN_LINES = 1500

EXTENSIONS = {".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".html", ".sh"}
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__",
             ".tox", ".mypy_cache", ".pytest_cache", "dist", "build"}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXEMPTIONS = os.path.join(ROOT, "scripts", "file_size_exemptions.txt")


def iter_source_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if os.path.splitext(name)[1] in EXTENSIONS:
                yield os.path.join(dirpath, name)


def measure(path):
    with open(path, "rb") as f:
        data = f.read()
    return len(data), data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)


def load_exemptions():
    out = {}
    if not os.path.exists(EXEMPTIONS):
        return out
    with open(EXEMPTIONS, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = ln.split()
            if parts[0] == "GENERATED":
                out[parts[1]] = "GENERATED"
            else:
                path, size, lines = parts[0], int(parts[1]), int(parts[2])
                out[path] = (size, lines)
    return out


def main():
    report_only = "--report" in sys.argv
    write_ex = "--write-exemptions" in sys.argv
    exemptions = load_exemptions()
    violations, warnings, current = [], [], {}
    for path in iter_source_files():
        rel = os.path.relpath(path, ROOT)
        size, lines = measure(path)
        current[rel] = (size, lines)
        ex = exemptions.get(rel)
        if ex == "GENERATED":
            continue
        if ex is not None:
            if size > ex[0] or lines > ex[1]:
                violations.append(
                    f"RATCHET {rel}: {size} B / {lines} lines exceeds its "
                    f"recorded exemption ({ex[0]} B / {ex[1]} lines); "
                    "over-budget files may shrink but never grow")
            continue
        if size > BUDGET_BYTES or lines > BUDGET_LINES:
            violations.append(
                f"BUDGET {rel}: {size} B / {lines} lines exceeds the "
                f"{BUDGET_BYTES} B / {BUDGET_LINES} line budget")
        elif size > WARN_BYTES or lines > WARN_LINES:
            warnings.append(f"WARN {rel}: {size} B / {lines} lines")
    if write_ex:
        with open(EXEMPTIONS, "w", encoding="utf-8") as f:
            f.write("# Files over the size budget when the lint was "
                    "introduced (ratchet: these may shrink, never grow).\n")
            f.write("# Format: <path> <bytes> <lines>\n")
            for rel in sorted(current):
                size, lines = current[rel]
                if size > BUDGET_BYTES or lines > BUDGET_LINES:
                    f.write(f"{rel} {size} {lines}\n")
        print(f"wrote {EXEMPTIONS}")
        return 0
    for w in warnings:
        print(w)
    for v in violations:
        print(v)
    print(f"checked {len(current)} source files: "
          f"{len(violations)} violations, {len(warnings)} warnings")
    if violations and not report_only:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
