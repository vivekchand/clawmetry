#!/usr/bin/env python3
"""Import-boundary check (Refactor Phase 0 guardrail, report-only).

Rules encoded:
  A. Route modules (routes/*.py) must not import the ``dashboard``
     monolith, except files listed in
     ``scripts/import_boundary_allowlist.txt`` (the documented bridge
     list). New entries need a reason and an expiry in that file.
  B. Cross-module imports of private names (leading underscore) from
     another module in this repo are reported as boundary smells.

Phase 0 mode is report-only: this script always exits 0 unless
``--strict`` is passed, in which case rule A violations outside the
allowlist fail.
"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALLOWLIST = os.path.join(ROOT, "scripts", "import_boundary_allowlist.txt")
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__"}


def load_allowlist():
    out = set()
    if os.path.exists(ALLOWLIST):
        with open(ALLOWLIST, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if ln and not ln.startswith("#"):
                    out.add(ln.split()[0])
    return out


def imports_of(path):
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except (SyntaxError, UnicodeDecodeError):
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found.append((a.name, None))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                for a in node.names:
                    found.append((node.module, a.name))
    return found


def main():
    strict = "--strict" in sys.argv
    allow = load_allowlist()
    violations, smells = [], []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            in_routes = rel.startswith("routes" + os.sep)
            for module, imported in imports_of(path):
                top = module.split(".")[0]
                if in_routes and top == "dashboard" and rel not in allow:
                    violations.append(f"BOUNDARY {rel}: imports {module}")
                if imported and imported.startswith("_") and \
                        not imported.startswith("__"):
                    smells.append(
                        f"PRIVATE {rel}: imports private name "
                        f"{module}.{imported}")
    for v in violations:
        print(v)
    for s in sorted(set(smells)):
        print(s)
    print(f"boundary violations: {len(violations)}; "
          f"private-import smells: {len(set(smells))}")
    if strict and violations:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
