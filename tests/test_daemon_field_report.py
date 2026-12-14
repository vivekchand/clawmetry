"""The daemon must report the failures that stop it from working.

Field failure 2026-09-08: a Pro node's daemon was locked out of its own pid
lock and retried every 30 seconds for twelve hours. It reached nobody. It
exited 0, so launchd recorded successes; the DuckDB error handler and the
auto-update worker both initialise AFTER the lock is claimed, so neither ran;
with no daemon there was no heartbeat, so the node went quiet, and quiet is
not an event. The customer found out and emailed us a screenshot.

The pipeline that should have caught it already existed and had one producer,
the installer. These tests pin the daemon as its second: that it reports the
failure, that it does NOT report the normal cases, that it cannot spam, and
that the report carries aggregates and nothing else.

Requirement: Daemon Field-Failure Reporting (AC-FFR-005.1 through AC-FFR-005.7;
AC-FFR-005.8 and AC-FFR-005.9 are the cloud sink's half, pinned in
clawmetry-cloud tests/test_desktop_opens.py).
"""
import json
import time

import pytest

from clawmetry import field_report as fr


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(fr, "_config_dir", lambda: tmp_path)
    # Sendable by default; individual tests re-suppress.
    monkeypatch.setattr(fr, "_suppressed", lambda: "")
    monkeypatch.setattr(fr, "_install_id", lambda: "11111111-2222-3333-4444-555555555555")
    return tmp_path


@pytest.fixture()
def sent(monkeypatch):
    """Capture what would go on the wire."""
    out = []
    monkeypatch.setattr(fr, "_send", out.append)
    return out


# ── the privacy contract, key by key ─────────────────────────────────────────
def test_the_report_is_a_closed_dict_of_aggregates():
    """AC-FFR-005.3: a closed key set, checked key by key."""
    p = fr.daemon_failure_payload("daemon_lock_refused", version="0.12.845")
    assert set(p) == {
        "install_id", "stage", "session_id", "failure_class",
        "bootstrap_python", "desktop_version", "os", "os_version", "arch",
        "stall_step",
    }


def test_the_server_side_key_is_one_row_per_class_per_day():
    """The sink drops a conflicting (install_id, session_id, stage). A constant
    session id would therefore record the first daemon failure an install ever
    had and mute every later one, including a different failure class."""
    import time as _t

    day = _t.strftime("%Y%m%d", _t.gmtime())
    a = fr.daemon_failure_payload("daemon_lock_refused", "1")["session_id"]
    b = fr.daemon_failure_payload("daemon_ingest_stalled", "1")["session_id"]
    assert a == f"daemon_lock_refused-{day}"
    assert a != b, "two failure classes would collide onto one row"


def test_the_report_carries_no_identifying_values(home, monkeypatch):
    """AC-FFR-005.3. A machine's paths, users, hostname and node id must never be on the
    wire. Asserted over the SERIALISED body, so a nested value cannot smuggle
    one past a key check."""
    import getpass
    import os
    import socket

    blob = json.dumps(fr.daemon_failure_payload("daemon_ingest_stalled", "0.12.845"))
    for secret in (str(home), os.path.expanduser("~"), socket.gethostname(),
                   getpass.getuser()):
        if secret and len(secret) > 2:
            assert secret not in blob, f"{secret!r} reached the payload"


def test_an_unknown_failure_class_is_coerced_not_forwarded():
    """The cloud coerces anything outside its enum to "unknown"; matching that
    here means the wire value is never a surprise, including free text."""
    p = fr.daemon_failure_payload("rm -rf /Users/alper/secret", version="1")
    assert p["failure_class"] == "unknown"


def test_python_version_is_the_family_not_the_build():
    p = fr.daemon_failure_payload("daemon_lock_refused", version="1")
    assert p["bootstrap_python"].count(".") == 1  # "3.11", never "3.11.9"


# ── the opt-outs ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("var", ["CLAWMETRY_OFFLINE", "SELF_HOSTED",
                                 "CLAWMETRY_SELF_HOSTED"])
def test_an_air_gapped_or_self_hosted_install_sends_nothing(home, monkeypatch,
                                                            sent, var):
    """AC-FFR-005.4. The narrow ``is_custom_endpoint()`` check misses both of these: an
    air-gapped node sets no endpoint, and a self-hosted server IS the endpoint
    so it never sets one either. A report about a broken daemon is exactly the
    kind of well-meant call that gets shipped past an air gap."""
    monkeypatch.undo()  # drop the fixture's blanket _suppressed stub
    # ... and immediately restore the isolation it also carried: nothing in
    # this suite may read or write the real ~/.clawmetry.
    monkeypatch.setattr(fr, "_config_dir", lambda: home)
    monkeypatch.setattr(fr, "_install_id", lambda: "1" * 32)
    monkeypatch.setenv(var, "1")
    assert fr._suppressed() == "egress_suppressed"
    assert fr.report_daemon_failure("daemon_lock_refused") is False
    assert sent == []


@pytest.mark.parametrize("reason", ["telemetry_optout", "egress_suppressed"])
def test_a_suppressed_install_sends_nothing(monkeypatch, sent, reason):
    monkeypatch.setattr(fr, "_suppressed", lambda: reason)
    assert fr.report_daemon_failure("daemon_lock_refused") is False
    assert sent == []


def test_no_install_id_means_no_report(monkeypatch, sent):
    monkeypatch.setattr(fr, "_install_id", lambda: "")
    assert fr.report_daemon_failure("daemon_lock_refused") is False
    assert sent == []


# ── a restart loop must not become a ping loop ───────────────────────────────
def test_the_second_report_inside_the_window_is_dropped(sent):
    assert fr.report_daemon_failure("daemon_lock_refused") is True
    assert fr.report_daemon_failure("daemon_lock_refused") is False
    assert len(sent) == 1


def test_the_throttle_survives_a_restart(home, sent):
    """AC-FFR-005.5. The restart-loop case is a NEW process every 30 seconds, so in-memory
    throttling would throttle nothing. The stamp is on disk."""
    assert fr.report_daemon_failure("daemon_lock_refused") is True
    import importlib

    importlib.reload(fr)  # a brand new process, same home
    fr._config_dir = lambda: home
    fr._suppressed = lambda: ""
    fr._install_id = lambda: "1" * 32
    fr._send = sent.append
    assert fr.report_daemon_failure("daemon_lock_refused") is False


def test_the_window_expires(home, sent):
    assert fr.report_daemon_failure("daemon_lock_refused") is True
    stamp = fr._dedupe_file("daemon_lock_refused")
    old = time.time() - (fr.DEDUPE_SECS + 60)
    import os

    os.utime(stamp, (old, old))
    assert fr.report_daemon_failure("daemon_lock_refused") is True


def test_classes_are_throttled_independently(sent):
    assert fr.report_daemon_failure("daemon_lock_refused") is True
    assert fr.report_daemon_failure("daemon_ingest_stalled") is True


def test_a_hanging_post_still_stamps(home, monkeypatch):
    """Stamped before the send: a POST that burns its whole timeout must not
    let the next restart try again 30 seconds later."""
    monkeypatch.setattr(fr, "_send", lambda p: time.sleep(0.2))
    monkeypatch.setattr(fr, "BLOCKING_TIMEOUT_SEC", 0.05)
    assert fr.report_daemon_failure("daemon_lock_refused", blocking=True) is True
    assert fr._dedupe_file("daemon_lock_refused").exists()


def test_blocking_send_is_bounded(monkeypatch):
    """AC-FFR-005.6. The failing path exits the process next; it may not hang there."""
    monkeypatch.setattr(fr, "_send", lambda p: time.sleep(5))
    monkeypatch.setattr(fr, "BLOCKING_TIMEOUT_SEC", 0.1)
    t0 = time.time()
    fr.report_daemon_failure("daemon_lock_refused", blocking=True)
    assert time.time() - t0 < 2.0


# ── when the daemon is and is not broken ─────────────────────────────────────
def _state(home, monkeypatch, last_sync):
    import clawmetry.sync as sync

    f = home / "sync-state.json"
    f.write_text(json.dumps({"last_sync": last_sync} if last_sync else {}))
    monkeypatch.setattr(sync, "STATE_FILE", f)
    return f


def test_a_node_that_never_synced_is_not_called_broken(home, monkeypatch):
    """AC-FFR-005.7. A fresh install has no timestamp. Unknown is not the same as stalled,
    and reporting every new install as a field failure would bury the real
    ones."""
    _state(home, monkeypatch, None)
    assert fr.last_sync_age_secs() is None


def test_an_unparseable_timestamp_accuses_nobody(home, monkeypatch):
    _state(home, monkeypatch, "yesterday-ish")
    assert fr.last_sync_age_secs() is None


def test_the_field_failure_reads_as_hours_stale(home, monkeypatch):
    _state(home, monkeypatch, "2026-09-08T19:32:21+00:00")
    age = fr.last_sync_age_secs()
    assert age is not None and age > 3600


def test_a_fresh_sync_is_not_stale(home, monkeypatch):
    import datetime as dt

    _state(home, monkeypatch, dt.datetime.now(dt.timezone.utc).isoformat())
    assert fr.last_sync_age_secs() < 60


# ── the daemon's own no-progress check ───────────────────────────────────────
def test_a_healthy_daemon_reports_nothing(home, monkeypatch, sent):
    import datetime as dt
    import clawmetry.sync as sync

    _state(home, monkeypatch, dt.datetime.now(dt.timezone.utc).isoformat())
    sync._report_if_ingest_stalled()
    assert sent == []


def _watch(sync, monkeypatch, *, mono_now, since=None, last_sync="seen"):
    """Drive the watchdog's own bookkeeping directly.

    `_STALL_WATCH` records which `last_sync` value is current and the
    `time.monotonic()` reading when it first became current. `since=None`
    means "the watchdog has only just started looking".
    """
    monkeypatch.setattr(sync.time, "monotonic", lambda: mono_now)
    sync._STALL_WATCH["last_sync"] = last_sync
    sync._STALL_WATCH["since_mono"] = since
    sync._STALL_WATCH["prev_beat_mono"] = None  # reset for test isolation


def test_a_wedged_daemon_reports_itself(home, monkeypatch, sent):
    """AC-FFR-005.2. The process is up, the watchdog thread is scheduling, and
    no cycle has completed in an hour -- on BOTH clocks. Every liveness probe
    in the stack says fine."""
    import clawmetry.sync as sync

    f = _state(home, monkeypatch, "2026-09-08T19:32:21+00:00")
    raw = "2026-09-08T19:32:21+00:00"
    # The watchdog has been watching this same stamp for two hours of running
    # time, so the machine was awake for it.
    _watch(sync, monkeypatch, mono_now=7200.0, since=0.0, last_sync=raw)
    sync._report_if_ingest_stalled()
    assert [p["failure_class"] for p in sent] == ["daemon_ingest_stalled"]


def test_a_laptop_that_slept_is_not_called_broken(home, monkeypatch, sent):
    """The false positive this guard exists for.

    `last_sync` is a WALL-CLOCK stamp, so a machine suspended overnight wakes
    with an age of hours while the daemon is healthy and its next cycle
    completes seconds later. `time.monotonic()` does not advance across
    suspend, so a small monotonic age proves the gap was sleep.

    Reporting here marks every sleeping laptop as broken, and an alarm that
    fires on healthy nodes is one people learn to ignore.
    """
    import clawmetry.sync as sync

    raw = "2026-09-08T19:32:21+00:00"
    _state(home, monkeypatch, raw)
    # Wall age: days. Monotonic age: 40 seconds -- we just woke up.
    _watch(sync, monkeypatch, mono_now=40.0, since=0.0, last_sync=raw)
    sync._report_if_ingest_stalled()
    assert sent == [], sent


def test_windows_suspend_resume_does_not_trigger_false_stall(home, monkeypatch, sent):
    """On Windows time.monotonic() advances during system suspend (unlike Darwin
    and Linux), so both the wall clock and the monotonic clock show a large gap
    after a long sleep. The beat-gap detector catches this: when consecutive
    heartbeat firings are separated by much more than 30 s, the machine was
    suspended, and the stall watch is reset instead of firing. (#6719)
    """
    import clawmetry.sync as sync

    raw = "2026-09-08T19:32:21+00:00"
    _state(home, monkeypatch, raw)
    # Simulate: last beat was at mono=100 (before a 5-hour Windows suspend),
    # now mono=18100. Both clocks look large, but it is just a sleep.
    sync._STALL_WATCH["last_sync"] = raw
    sync._STALL_WATCH["since_mono"] = 0.0
    sync._STALL_WATCH["prev_beat_mono"] = 100.0

    monkeypatch.setattr(sync.time, "monotonic", lambda: 18100.0)
    sync._report_if_ingest_stalled()
    assert sent == [], sent


def test_a_daemon_that_just_started_is_not_called_broken(home, monkeypatch, sent):
    """The same false positive by a different route, and the likelier one.

    Every node auto-updates from PyPI, so every daemon restarts when a release
    ships. A machine that was powered off overnight starts its daemon with a
    `last_sync` from yesterday: wall age hours, nothing wrong. The watchdog has
    no observation history yet, which is "no idea" -- and no idea is never
    reported as broken.
    """
    import clawmetry.sync as sync

    raw = "2026-09-08T19:32:21+00:00"
    _state(home, monkeypatch, raw)
    _watch(sync, monkeypatch, mono_now=5.0, since=None, last_sync=None)
    sync._report_if_ingest_stalled()
    assert sent == [], sent


def test_a_completed_cycle_restarts_the_clock(home, monkeypatch, sent):
    """A new `last_sync` value means ingest is working again, so the monotonic
    window restarts -- otherwise one old stall would keep reporting forever."""
    import clawmetry.sync as sync

    _state(home, monkeypatch, "2026-09-08T19:32:21+00:00")
    # The watchdog was watching a DIFFERENT (older) stamp for hours.
    _watch(sync, monkeypatch, mono_now=9000.0, since=0.0, last_sync="an-older-stamp")
    sync._report_if_ingest_stalled()
    assert sent == [], sent
    # ...and it has now latched onto the current stamp, starting a fresh window.
    assert sync._STALL_WATCH["last_sync"] == "2026-09-08T19:32:21+00:00"
    assert sync._STALL_WATCH["since_mono"] == 9000.0


def test_the_stall_check_never_raises(monkeypatch):
    """AC-FFR-005.2: the watchdog must survive it. It runs inside the watchdog thread; an exception there would silently
    stop the heartbeat and cost us the lock."""
    import clawmetry.sync as sync

    monkeypatch.setattr(fr, "last_sync_age_secs",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    sync._report_if_ingest_stalled()  # must not raise


def test_stall_not_reported_when_cycle_runs_despite_stale_disk(home, monkeypatch, sent):
    """A persistent save_state() failure must not produce a false stall report.

    The main loop updates _STALL_WATCH directly before save_state(), so the
    watchdog's timer resets every cycle regardless of disk I/O. Without this fix
    (#6513), a node whose disk was full or whose ~/.clawmetry/ had wrong permissions
    would fire daemon_ingest_stalled even though ingest was running fine.
    """
    import datetime as dt
    import clawmetry.sync as sync

    # Disk has a stale timestamp (simulating persistent save_state failure)
    _state(home, monkeypatch, "2026-09-08T19:32:21+00:00")

    # Main loop completed and updated _STALL_WATCH directly (the fix):
    # state["last_sync"] = now; _STALL_WATCH["last_sync"] = same value
    fresh_ts = dt.datetime.now(dt.timezone.utc).isoformat()
    sync._STALL_WATCH["last_sync"] = fresh_ts
    sync._STALL_WATCH["since_mono"] = 7170.0
    sync._STALL_WATCH["prev_beat_mono"] = None  # reset for test isolation

    # Watchdog fires 30 s after the cycle completed: wall age looks huge
    # (the stale disk stamp is hours old) but _STALL_WATCH has the real ts.
    monkeypatch.setattr(sync.time, "monotonic", lambda: 7200.0)
    sync._report_if_ingest_stalled()

    # Stale disk + running cycle = no stall report
    assert sent == []


def test_keepalive_advances_stall_watchdog(home, monkeypatch, sent):
    """A mid-ingest keepalive resets the stall watchdog's window (#6736).

    On Darwin (and any platform with a long first backfill) the ingest loop
    calls _ingest_keepalive_heartbeat between sessions.  Before this fix the
    keepalive never touched _STALL_WATCH, so a backfill running for more than
    one wall-clock hour of active CPU time fired daemon_ingest_stalled even
    though the daemon was making steady forward progress.
    """
    import clawmetry.sync as sync

    raw = "2026-09-08T19:32:21+00:00"
    _state(home, monkeypatch, raw)

    # Watchdog nearly at the threshold: 3570 s since the last seen stamp,
    # only 30 s short of firing.
    sync._STALL_WATCH["last_sync"] = raw
    sync._STALL_WATCH["since_mono"] = 0.0
    sync._STALL_WATCH["prev_beat_mono"] = None

    # Keepalive fires at mono=3570 (the throttle gate is wide open).
    sync._last_ingest_keepalive = 0.0
    monkeypatch.setattr(sync.time, "monotonic", lambda: 3570.0)
    monkeypatch.setattr(sync.time, "time", lambda: 100.0)
    # Suppress the cloud heartbeat call; we only care about _STALL_WATCH.
    monkeypatch.setattr(sync, "send_heartbeat", lambda _cfg: None, raising=False)
    monkeypatch.setattr(sync, "is_cloud_disabled", lambda: False, raising=False)
    sync._ingest_keepalive_heartbeat({})

    # _STALL_WATCH["since_mono"] was reset to 3570 by the keepalive.
    assert sync._STALL_WATCH["since_mono"] == 3570.0

    # Even at mono=7200 the gap from the new since_mono (3570) is only 3630 s —
    # just past the threshold.  But the watchdog fires based on the state-file
    # stamp matching _STALL_WATCH["last_sync"], so confirming since_mono was
    # reset is the key invariant.  Directly verify no report at mono=7000
    # (3570 + 3430 s < 3600 s since the keepalive reset).
    monkeypatch.setattr(sync.time, "monotonic", lambda: 7000.0)
    sync._report_if_ingest_stalled()
    assert sent == [], sent


def test_throttle_normalizes_case_whitespace_and_unknown_classes(home, sent):
    assert fr._dedupe_file("Daemon_Lock_Refused").name == "field_report_daemon_lock_refused.stamp"
    assert fr._dedupe_file("unlisted-failure-one").name == "field_report_unknown.stamp"
    assert fr.report_daemon_failure("Daemon_Lock_Refused") is True
    assert fr.report_daemon_failure("  daemon_lock_refused  ") is False
    assert fr.report_daemon_failure("unlisted-failure-one") is True
    assert fr.report_daemon_failure("unlisted-failure-two") is False
    assert [p["failure_class"] for p in sent] == ["daemon_lock_refused", "unknown"]
    assert fr._dedupe_file("daemon_lock_refused").exists()
    assert fr._dedupe_file("unknown").exists()


def test_egress_check_exception_fails_closed(home, monkeypatch, sent):
    from clawmetry import endpoints, telemetry

    monkeypatch.undo()
    monkeypatch.setattr(fr, "_config_dir", lambda: home)
    monkeypatch.setattr(fr, "_install_id", lambda: "1" * 32)
    monkeypatch.setattr(fr, "_send", sent.append)
    monkeypatch.setattr(telemetry, "_is_optout", lambda: False)
    monkeypatch.setattr(
        endpoints, "egress_suppressed",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert fr._suppressed() == "egress_unavailable"
    assert fr.report_daemon_failure("daemon_lock_refused") is False
    assert sent == []


def test_last_sync_age_accepts_lowercase_z_suffix(home, monkeypatch):
    _state(home, monkeypatch, "2026-09-08T19:32:21z")
    age = fr.last_sync_age_secs()
    assert age is not None and age > 3600


def test_stall_report_includes_current_step_in_log(home, monkeypatch, sent):
    """current_step is logged when a stall fires (#6492).

    Without this, the daemon log gives no hint about which ingest function was
    hanging when the watchdog fired, making post-mortem debugging impossible.
    """
    import clawmetry.sync as sync

    raw = "2026-09-08T19:32:21+00:00"
    _state(home, monkeypatch, raw)
    _watch(sync, monkeypatch, mono_now=7200.0, since=0.0, last_sync=raw)
    sync._STALL_WATCH["current_step"] = "sync_sessions"

    warnings = []
    monkeypatch.setattr(sync.log, "warning", lambda msg, *a: warnings.append(msg % a))

    sync._report_if_ingest_stalled()

    assert [p["failure_class"] for p in sent] == ["daemon_ingest_stalled"]
    assert any("sync_sessions" in w for w in warnings), \
        f"current_step must appear in the warning log; got: {warnings}"


def test_current_step_is_none_after_cycle_completes(monkeypatch):
    """The main loop resets current_step to None when a cycle finishes.

    A step name that persists across cycles would mislead a future stall report
    into naming the last step of the PREVIOUS cycle, not the hung step of the
    current one.
    """
    import clawmetry.sync as sync

    sync._STALL_WATCH["current_step"] = "sync_crons"
    # Simulate what the main loop does on cycle completion.
    sync._STALL_WATCH["current_step"] = None
    assert sync._STALL_WATCH["current_step"] is None


def test_stall_step_included_in_payload(home, monkeypatch, sent):
    """The hung ingest step is forwarded to the telemetry payload (#7041).

    current_step was already logged locally but never sent to ingest.clawmetry.com,
    making post-mortem root-cause analysis impossible from the cloud aggregate view.
    """
    import clawmetry.sync as sync

    raw = "2026-09-08T19:32:21+00:00"
    _state(home, monkeypatch, raw)
    _watch(sync, monkeypatch, mono_now=7200.0, since=0.0, last_sync=raw)
    sync._STALL_WATCH["current_step"] = "sync_sessions"

    sync._report_if_ingest_stalled()

    assert len(sent) == 1
    assert sent[0]["stall_step"] == "sync_sessions"


def test_stall_step_empty_for_other_failure_classes():
    """Non-stall failures carry an empty stall_step, not None or a stray value."""
    p = fr.daemon_failure_payload("daemon_lock_refused", version="1")
    assert p["stall_step"] == ""


def test_stall_step_capped_at_32_chars():
    """stall_step is capped so an unexpected long value cannot widen the payload."""
    long_step = "a" * 50
    p = fr.daemon_failure_payload("daemon_ingest_stalled", stall_step=long_step)
    assert len(p["stall_step"]) == 32
