"""Regression test for the duplicate ``run_daemon`` shadow in clawmetry/sync.py.

Audit on 2026-05-13 (P0 #2 + P0 #3) found that ``clawmetry/sync.py`` defined
``run_daemon`` twice:

- ~line 4641: the LIVE definition that ``python -m clawmetry.sync`` actually
  executes via the module-level ``if __name__ == "__main__"`` guard.
- ~line 5281: a 24-line dead SHADOW that overwrote the live name at import
  time. ``from clawmetry import sync; sync.run_daemon()`` resolved to this
  shadow, and ``cli.py`` (``clawmetry sync``) called it -- meaning two of the
  three ways to run the daemon executed completely different code paths.

The shadow was deleted in PR ``cleanup/delete-duplicate-run-daemon-2026-05-13``.
This test ensures it doesn't sneak back in (e.g., a future PR copy-pasting a
helper from the bottom of the file).
"""

import inspect


def test_run_daemon_resolves_to_live_definition():
    """The imported daemon must be defined before the module calls it."""
    from clawmetry import sync

    # A definition after this guard can replace the CLI's entry point on
    # import, but cannot be the one started by python -m clawmetry.sync.
    assert inspect.getsourcefile(sync.run_daemon) == inspect.getsourcefile(sync)
    lines = inspect.getsource(sync).splitlines()
    guard = 'if __name__ == "__main__":'
    main_line = next(
        (i for i, text in enumerate(lines, 1) if text.startswith(guard)), None
    )
    assert main_line is not None, "Missing __main__ guard in clawmetry/sync.py"
    line = inspect.getsourcelines(sync.run_daemon)[1]
    assert line < main_line, (
        f"sync.run_daemon resolves to line {line}, after the __main__ guard "
        f"on line {main_line}. Check clawmetry/sync.py for a shadow definition."
    )


def test_run_daemon_defined_exactly_once():
    """Belt-and-braces: scan the source file for ``def run_daemon`` at column 0
    and assert there is exactly one occurrence. Catches the regression even if
    someone manages to add a shadow that happens to be picked up first.
    """
    from clawmetry import sync

    src_path = inspect.getsourcefile(sync)
    assert src_path is not None
    with open(src_path, "r", encoding="utf-8") as f:
        src = f.read()
    count = sum(1 for line in src.splitlines() if line.startswith("def run_daemon"))
    assert count == 1, (
        f"Expected exactly one top-level `def run_daemon` in {src_path}, "
        f"found {count}. See tests/test_run_daemon_uniqueness.py docstring "
        f"for the history."
    )
