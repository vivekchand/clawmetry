"""Regression for field-failures #5800 / #5801 / #5829-#5834 / #5853-#5858
(``daemon_ingest_stalled`` on Darwin py3.14, Linux py3.12, and, after each
earlier fix missed one more call, again on Darwin py3.10/3.11/3.12/3.14 and
Linux py3.10/3.12 -- twice).

``run_daemon``'s steady-state ``while True:`` cycle wraps almost every ingest
call in its own ``try/except`` so one bad data source cannot take down the
rest -- see the many "non-fatal" log lines throughout the loop in
``clawmetry/sync.py``. Seven calls (memory, the two session syncs, the
subagent/flow snapshot, session metadata, crons, and log-line sync) were the
exception: they ran bare. A persistent exception in any one of them -- e.g.
one session file that parses the same wrong way on every retry -- aborted the
WHOLE cycle before it ever reached ``state["last_sync"] = ...``, and because
``state = load_state()`` re-reads the same broken input at the top of the
next cycle too, that single bad source froze ``last_sync`` forever. The
daemon process stays up and the separate lock-heartbeat thread
(``_start_lock_heartbeat`` / ``_report_if_ingest_stalled``) keeps touching
its heartbeat file the whole time, so nothing looks dead -- until
``field_report.last_sync_age_secs()`` crosses ``CLAWMETRY_STALLED_INGEST_SECS``
(1h) and the daemon reports itself as ``daemon_ingest_stalled``. #5802 fixed
the first six calls; ``sync_logs`` kept running bare a few lines further down
the same loop (it is gated behind its own throttle interval, so it was easy
to miss in the earlier sweep), and the field failure recurred on six more
OS/Python combinations the very next day. A third sweep found ``save_state``
itself -- the call that actually persists ``last_sync`` to disk -- still bare
a few lines further down: even after ``state["last_sync"]`` was updated in
memory, a persistent write failure there (disk full, a transient permission
error) never reached disk, and skipped the heartbeat/alerts/detector passes
for that cycle too.

This test parses ``clawmetry/sync.py`` with ``ast`` rather than importing it,
so it needs no daemon dependencies (DuckDB, cryptography, ...) and runs in the
fast syntax/lint job.
"""
from __future__ import annotations

import ast
import os

SYNC_PATH = os.path.join(
    os.path.dirname(__file__), "..", "clawmetry", "sync.py"
)

# The calls that used to run outside any try/except in the steady-state
# loop. A persistent exception in any one of them must not stop the others,
# and must not stop `state["last_sync"]` from advancing.
TARGET_CALLS = frozenset({
    "load_state",
    "sync_memory",
    "sync_sessions",
    "sync_claude_cli_sessions",
    "sync_system_snapshot",
    "sync_session_metadata",
    "sync_crons",
    "sync_logs",
    "save_state",
})


def _parse_sync_module() -> ast.Module:
    with open(SYNC_PATH, encoding="utf-8") as f:
        return ast.parse(f.read(), filename=SYNC_PATH)


def _find_run_daemon(tree: ast.Module) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "run_daemon":
            return node
    raise AssertionError("clawmetry/sync.py must define run_daemon()")


def _subscript_key(slice_node):
    """The literal key of a ``foo[key]`` subscript, across ast.Index-era and
    modern (3.9+) subscript shapes."""
    node = slice_node
    if hasattr(ast, "Index") and isinstance(node, ast.Index):  # pragma: no cover
        node = node.value
    if isinstance(node, ast.Constant):
        return node.value
    return None


def _sets_last_sync(node: ast.AST) -> bool:
    """True if ``node`` (or something inside it) assigns ``state["last_sync"]``."""
    for n in ast.walk(node):
        if not isinstance(n, ast.Assign):
            continue
        for target in n.targets:
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id == "state"
                and _subscript_key(target.slice) == "last_sync"
            ):
                return True
    return False


def _find_steady_state_loop(run_daemon: ast.FunctionDef) -> ast.While:
    """The infinite ``while True:`` cycle body that must reach
    ``state["last_sync"] = ...`` on every iteration that doesn't hard-crash."""
    candidates = [
        n for n in ast.walk(run_daemon)
        if isinstance(n, ast.While)
        and isinstance(n.test, ast.Constant)
        and n.test.value is True
    ]
    assert candidates, (
        "run_daemon() must contain a `while True:` steady-state sync cycle"
    )
    steady_state = [n for n in candidates if _sets_last_sync(n)]
    assert steady_state, (
        "Could not find the `while True:` loop that sets "
        "state['last_sync'] inside run_daemon() -- this test's structural "
        "assumptions about the sync cycle may be stale."
    )
    # There should be exactly one; if a refactor introduces more, checking
    # all of them is still correct (each must isolate its ingest calls).
    return steady_state[0]


def _find_cycle_try(loop: ast.While) -> ast.Try:
    """The single big ``try: ... except Exception: log "Sync cycle error"``
    that wraps the ENTIRE cycle body -- the outermost safety net that keeps
    the daemon process itself alive across a bad cycle. It must not be
    confused with an inner, per-call try/except: everything in this loop is
    "inside" the outer try, so checking against it alone would always read
    as guarded. What matters is whether a call has its OWN (nested) try
    between it and this outer one.
    """
    tries = [s for s in loop.body if isinstance(s, ast.Try)]
    assert len(tries) == 1, (
        "Expected exactly one top-level try/except wrapping the whole "
        f"steady-state cycle body, found {len(tries)}"
    )
    return tries[0]


def _unguarded_target_calls(loop: ast.While) -> set:
    """Names from TARGET_CALLS that are reachable inside the cycle's outer
    try body WITHOUT passing through a NESTED try first -- i.e. a raise
    there would propagate all the way out to the outer "Sync cycle error"
    handler, abandoning every ingest step still to come in that cycle
    (including `state["last_sync"] = ...`), instead of being logged and
    skipped so the cycle still completes.
    """
    outer_try = _find_cycle_try(loop)
    unguarded: set = set()

    def walk(node: ast.AST, under_try: bool) -> None:
        # A node can itself BE a (nested) Try -- e.g. when a top-level
        # statement of the outer try's body is `try: mem = sync_memory(...)
        # except: ...`. Check the node itself, not only its children, or
        # that whole nested try is missed and everything inside it is
        # judged by the (stale) flag its caller passed in.
        under_try = under_try or isinstance(node, ast.Try)
        for child in ast.iter_child_nodes(node):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id in TARGET_CALLS
                and not under_try
            ):
                unguarded.add(child.func.id)
            walk(child, under_try)

    # Walk each top-level statement of the OUTER try's body starting fresh
    # (under_try=False) -- entering the outer try itself must not count as
    # protection, or every call in the cycle would trivially look "guarded".
    for stmt in outer_try.body:
        walk(stmt, False)
    return unguarded


def test_steady_state_cycle_isolates_every_ingest_call():
    tree = _parse_sync_module()
    run_daemon = _find_run_daemon(tree)
    loop = _find_steady_state_loop(run_daemon)

    unguarded = _unguarded_target_calls(loop)
    assert not unguarded, (
        "run_daemon()'s steady-state while-loop calls "
        f"{sorted(unguarded)} without wrapping each in its own try/except, "
        "like every other ingest call in that loop already does. An "
        "exception there aborts the ENTIRE sync cycle before reaching "
        "`state[\"last_sync\"] = ...`, and since the next cycle reloads the "
        "same on-disk state, a persistent failure in just one of these "
        "freezes last_sync forever -- the daemon_ingest_stalled field "
        "failure (#5800, #5801), reported by a separate heartbeat thread "
        "that has no idea the main cycle stopped completing."
    )


def test_target_calls_are_still_present_in_the_loop():
    """Sanity check that the six calls this test protects still exist in the
    loop under their expected names -- guards against the regression test
    silently checking nothing after a rename/refactor."""
    tree = _parse_sync_module()
    run_daemon = _find_run_daemon(tree)
    loop = _find_steady_state_loop(run_daemon)

    found = {
        node.func.id
        for node in ast.walk(loop)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in TARGET_CALLS
    }
    assert found == TARGET_CALLS, (
        f"Expected all of {sorted(TARGET_CALLS)} in the steady-state loop, "
        f"found {sorted(found)}. Update TARGET_CALLS if these were "
        "intentionally renamed or removed."
    )


def test_watchdog_names_the_ingest_call_in_progress():
    """Run the cycle up to last_sync with probes in place of the I/O.

    In particular, a stall in sync_backups used to implicate sync_crons,
    and one in the final log readers blamed whichever timed step ran last.
    """
    from functools import partial
    from types import SimpleNamespace

    loop = _find_steady_state_loop(_find_run_daemon(_parse_sync_module()))
    body = _find_cycle_try(loop).body
    end = next(i for i, stmt in enumerate(body) if _sets_last_sync(stmt))
    ingest = ast.Module(body=body[:end], type_ignores=[])
    calls = {
        node.func.id for node in ast.walk(ingest)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id.startswith(("sync_", "capture_", "load_state", "_dlq_replay"))
    }
    watch = {"current_step": None}
    seen = {}

    def probe(name, *args, **kwargs):
        seen[name] = watch["current_step"]
        if name == "load_state":
            return {}
        if name == "sync_openclaw_claude_sessions_via_index":
            return 0, set()
        return 0

    # Make every interval due, including the nested VM usage and log passes.
    env = dict(_STALL_WATCH=watch, config={}, paths={}, time=SimpleNamespace(time=lambda: 1))
    for timer in ("snapshot", "family", "tool_policy", "log_sync"):
        env["last_" + timer] = env[timer + "_interval"] = 0
    env.update({name: partial(probe, name) for name in calls})
    exec(compile(ingest, SYNC_PATH, "exec"), env)

    assert {"sync_system_snapshot", "sync_backups", "sync_talk_lifecycle_from_logs"} <= calls
    assert seen == {name: name for name in calls}


def test_watchdog_tracks_cycle_completion():
    """A failed checkpoint must not leave the watchdog timing the previous step."""
    from datetime import datetime, timezone
    from types import SimpleNamespace

    loop = _find_steady_state_loop(_find_run_daemon(_parse_sync_module()))
    body = _find_cycle_try(loop).body
    start = next(i for i, stmt in enumerate(body) if _sets_last_sync(stmt))
    # Run the real completion block up to the first guarded I/O (the store flush).
    stop = next(i for i in range(start, len(body)) if isinstance(body[i], ast.Try))
    completion = ast.Module(body=body[start:stop], type_ignores=[])

    state = {"last_sync": "old"}
    watch = {"last_sync": "old", "since_mono": 0.0, "current_step": "sync_crons"}
    clock = SimpleNamespace(monotonic=lambda: 42.0, time=lambda: 9000.0)
    env = dict(state=state, _STALL_WATCH=watch, time=clock, datetime=datetime, timezone=timezone)
    exec(compile(completion, SYNC_PATH, "exec"), env)

    assert watch["current_step"] is None
    assert watch["last_sync"] == state["last_sync"] != "old"
    assert watch["since_mono"] == 42.0
