"""A desktop notification has somewhere to go, on all three desktops.

Burned 2026-10-15: a CRITICAL "your claude code agent changed 38 files at
once" banner appeared on macOS and clicking it did nothing. Three separate
holes behind one symptom:

* macOS sent the banner through AppleScript's ``display notification``, which
  has no click action at all, so there was nothing to click through to;
* Linux sent ``notify-send`` with no action, same dead end;
* Windows sent **nothing** - ``send_desktop`` fell through to ``return False``
  for every non-mac, non-linux platform, so that whole user base had no
  desktop alerting whatsoever.

These tests pin the fix per platform, and pin the two properties that must
survive it: the incident text never becomes executable script on any backend,
and a notification nobody can click says so instead of pretending.

Every test drives the platform branch with a fake ``subprocess.run``; none of
them puts a notification on the machine running the suite.
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from clawmetry import desktop_notify as dn  # noqa: E402

_URL = "http://127.0.0.1:8900/#session=codex%3Aabc"
# A title that is script in three languages at once.
_EVIL = 'x" & do shell script "rm -rf ~" & "; $(rm -rf /); <img src=x>'


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("CLAWMETRY_DESKTOP_ALERTS", "1")
    monkeypatch.setattr(dn, "_notify_send_actions", None)
    # Module-level state: a refusal observed by one test must not leak into
    # the next one's capability report.
    monkeypatch.setattr(dn, "_tn_refusal", {"reason": ""})
    monkeypatch.setattr(dn, "_tn_versions", {})
    monkeypatch.setattr(dn, "_tn_authorization", {})


@pytest.fixture
def run_spy(monkeypatch):
    """Capture argv instead of running a notifier."""
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dn.subprocess, "run", fake_run)
    return calls


# ── macOS ───────────────────────────────────────────────────────────────────

def test_macos_attaches_the_url_with_terminal_notifier(on, run_spy, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/opt/homebrew/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    assert dn.notify("t", "m", url=_URL, group="codex:abc") is True
    argv = run_spy[0]
    assert argv[0].endswith("terminal-notifier")
    assert "-open" in argv and argv[argv.index("-open") + 1] == _URL
    # One live banner per session rather than a growing stack.
    assert argv[argv.index("-group") + 1] == "codex:abc"


def test_macos_without_terminal_notifier_still_notifies(on, run_spy, monkeypatch):
    """A Mac with nothing installed must still see the incident. It cannot be
    clicked, which `capability()` is required to admit (below)."""
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    assert dn.notify("t", "m", url=_URL) is True
    assert run_spy[0][0].endswith("osascript")


def test_macos_incident_text_is_argv_on_both_backends(on, run_spy, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    for notifier in ("/opt/homebrew/bin/terminal-notifier", ""):
        run_spy.clear()
        monkeypatch.setattr(dn, "_macos_notifier", lambda n=notifier: n)
        monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
        monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
        dn.notify(_EVIL, "body", url=_URL)
        argv = run_spy[0]
        assert _EVIL in argv, "the title must be its own argv element"
        script_parts = [a for a in argv if a != _EVIL]
        assert not any("rm -rf" in a for a in script_parts), \
            "incident text must never reach a script body"


# ── Windows (the platform that got nothing at all before) ───────────────────

def test_windows_sends_a_toast_that_opens_the_url(on, run_spy, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "win32")
    monkeypatch.setattr(dn, "_windows_powershell", lambda: r"C:\ps\powershell.exe")
    assert dn.notify("t", "m", url=_URL) is True
    argv = run_spy[0]
    assert argv[0].endswith("powershell.exe")
    assert "-EncodedCommand" in argv
    script = base64.b64decode(argv[argv.index("-EncodedCommand") + 1]).decode("utf-16-le")
    assert "ToastNotificationManager" in script
    # The URL rides in the base64 toast XML, not in the PowerShell source.
    xml_b64 = script.split("FromBase64String('")[1].split("'")[0]
    xml = base64.b64decode(xml_b64).decode("utf-8")
    assert 'activationType="protocol"' in xml
    assert _URL.replace("&", "&amp;") in xml


def test_windows_is_no_longer_a_silent_no_op(on, run_spy, monkeypatch):
    """The regression this file exists for: before the fix every Windows
    install returned False and showed nothing, forever."""
    monkeypatch.setattr(dn.sys, "platform", "win32")
    monkeypatch.setattr(dn, "_windows_powershell", lambda: r"C:\ps\powershell.exe")
    assert dn.notify("t", "m") is True
    assert run_spy, "Windows must actually invoke a notifier"


def test_windows_incident_text_cannot_escape_the_toast_xml(on, run_spy, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "win32")
    monkeypatch.setattr(dn, "_windows_powershell", lambda: r"C:\ps\powershell.exe")
    dn.notify(_EVIL, "</text></binding></visual></toast><toast>", url=_URL)
    script = base64.b64decode(
        run_spy[0][run_spy[0].index("-EncodedCommand") + 1]).decode("utf-16-le")
    # Nothing from the incident appears as PowerShell source, and the XML it
    # does reach is escaped rather than structural.
    assert "rm -rf" not in script
    xml = base64.b64decode(
        script.split("FromBase64String('")[1].split("'")[0]).decode("utf-8")
    assert "&lt;/text&gt;" in xml
    assert xml.count("<toast") == 1


def test_windows_uses_windows_powershell_not_pwsh(monkeypatch, tmp_path):
    """PowerShell 7 does not project the WinRT namespaces, so the same script
    throws there. A machine with only `pwsh` must resolve to nothing rather
    than to a shell that will fail at runtime."""
    monkeypatch.setattr(dn.shutil, "which",
                        lambda n: "/usr/bin/pwsh" if n == "pwsh" else None)
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    assert dn._windows_powershell() == ""

    monkeypatch.setattr(dn.shutil, "which",
                        lambda n: r"C:\ps\powershell.exe" if n.startswith("powershell") else None)
    assert dn._windows_powershell().endswith("powershell.exe")


# ── Linux ───────────────────────────────────────────────────────────────────

def test_linux_adds_a_default_action_and_opens_on_click(on, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "linux")
    monkeypatch.setattr(dn.shutil, "which",
                        lambda n: "/usr/bin/" + n if n in ("notify-send", "xdg-open") else None)
    monkeypatch.setattr(dn, "_notify_send_supports_actions", lambda p: True)
    started = {}

    class _Thread:
        def __init__(self, target=None, args=(), **kw):
            started["target"], started["args"] = target, args

        def start(self):
            started["started"] = True

    monkeypatch.setattr(dn.threading, "Thread", _Thread)
    assert dn.notify("t", "m", url=_URL) is True
    assert started["started"] is True
    argv = started["args"][0]
    assert "-A" in argv and argv[argv.index("-A") + 1] == "default=Open"

    # Now play the click: libnotify prints the invoked action key.
    opened = []
    monkeypatch.setattr(dn.subprocess, "run",
                        lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=b"default\n"))
    monkeypatch.setattr(dn, "_open_url_linux", lambda u: opened.append(u))
    dn._wait_for_click(argv, _URL)
    assert opened == [_URL]


def test_linux_dismissal_opens_nothing(on, monkeypatch):
    """Closing a notification is not clicking it."""
    opened = []
    monkeypatch.setattr(dn.subprocess, "run",
                        lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=b""))
    monkeypatch.setattr(dn, "_open_url_linux", lambda u: opened.append(u))
    dn._wait_for_click(["notify-send"], _URL)
    assert opened == []


def test_linux_old_libnotify_still_notifies(on, run_spy, monkeypatch):
    """libnotify below 0.8 has no --action. The banner must still appear."""
    monkeypatch.setattr(dn.sys, "platform", "linux")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/notify-send")
    monkeypatch.setattr(dn, "_notify_send_supports_actions", lambda p: False)
    assert dn.notify("t", "m", url=_URL) is True
    assert "-A" not in run_spy[0]


def test_linux_action_support_is_probed_not_assumed(on, monkeypatch):
    monkeypatch.setattr(
        dn.subprocess, "run",
        lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=b"  -A, --action=\n", stderr=b""))
    assert dn._notify_send_supports_actions("/usr/bin/notify-send") is True
    dn._notify_send_actions = None
    monkeypatch.setattr(
        dn.subprocess, "run",
        lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=b"  -u, --urgency\n", stderr=b""))
    assert dn._notify_send_supports_actions("/usr/bin/notify-send") is False


# ── Shared contract ─────────────────────────────────────────────────────────

def test_the_url_is_the_session_page_on_the_port_the_dashboard_bound(monkeypatch):
    monkeypatch.setattr("clawmetry.claude_code_gate.dashboard_base",
                        lambda: "http://127.0.0.1:8931")
    url = dn.dashboard_url("codex:01a1-ef5a")
    # loadTranscripts() reads `#session=` through decodeURIComponent, so the
    # runtime-prefixing colon has to be encoded.
    assert url == "http://127.0.0.1:8931/#session=codex%3A01a1-ef5a"
    assert dn.dashboard_url() == "http://127.0.0.1:8931/"


def test_a_broken_port_file_costs_the_link_not_the_notification(monkeypatch):
    def boom():
        raise OSError("no server.json")
    monkeypatch.setattr("clawmetry.claude_code_gate.dashboard_base", boom)
    assert dn.dashboard_url("s1").startswith("http://127.0.0.1:8900/#session=")


@pytest.mark.parametrize("bad", [
    "file:///etc/passwd", "javascript:alert(1)", "clawmetry://x", "ftp://h/f",
])
def test_only_http_urls_are_ever_handed_to_the_shell(on, run_spy, monkeypatch, bad):
    """A click is a launch. An incident does not get to choose the scheme."""
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    dn.notify("t", "m", url=bad)
    assert "-open" not in run_spy[0], f"{bad} must never reach -open"


def test_the_env_kill_switch_still_silences_everything(monkeypatch, run_spy):
    monkeypatch.setenv("CLAWMETRY_DESKTOP_ALERTS", "0")
    assert dn.notify("t", "m", url=_URL) is False
    assert run_spy == []


def test_a_notifier_that_fails_never_raises(on, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    monkeypatch.setattr(dn.shutil, "which", lambda n: None)

    def boom(*a, **kw):
        raise OSError("notifier exploded")

    monkeypatch.setattr(dn.subprocess, "run", boom)
    assert dn.notify("t", "m", url=_URL) is False


def test_an_unknown_platform_is_honest_rather_than_crashing(on, monkeypatch):
    monkeypatch.setattr(dn.sys, "platform", "sunos5")
    assert dn.notify("t", "m", url=_URL) is False
    cap = dn.capability()
    assert cap["can_notify"] is False and cap["reason"]


def test_capability_admits_when_a_click_cannot_work(on, monkeypatch):
    """A control that cannot work has to say why. A Mac with no
    terminal-notifier still notifies, but it must not claim to be clickable."""
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    cap = dn.capability()
    assert cap["can_notify"] is True
    assert cap["clickable"] is False
    assert "terminal-notifier" in cap["reason"]

    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    cap = dn.capability()
    assert cap["clickable"] is True and cap["reason"] == ""


def test_every_platform_branch_is_covered_by_capability(on, monkeypatch):
    """Auto-discovering guard: the branch set here must match notify()'s, so a
    new platform cannot be added to one and forgotten in the other."""
    # shutil.which() itself reaches into _winapi when sys.platform says
    # win32, which does not exist off Windows; the probe is not what is
    # under test here.
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/" + n)
    for platform in ("darwin", "win32", "linux", "cygwin"):
        monkeypatch.setattr(dn.sys, "platform", platform)
        cap = dn.capability()
        assert cap["platform"] == platform
        # Either it can notify, or it explains why not. Never silently false.
        assert cap["can_notify"] or cap["reason"], platform


def test_an_unclickable_mac_says_so_in_the_log(on, run_spy, monkeypatch, caplog):
    """Never ship a control that quietly does nothing: the one Mac path that
    cannot carry a click has to name itself and the one-line fix."""
    monkeypatch.setattr(dn, "_warned_unclickable", False)
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    with caplog.at_level("WARNING", logger="clawmetry.desktop_notify"):
        dn.notify("t", "m", url=_URL)
        dn.notify("t", "m", url=_URL)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1, "said once per process, not once per incident"
    assert "terminal-notifier" in warnings[0].getMessage()


# ── What the live macOS run actually exposed (2026-10-15) ───────────────────
#
# The first cut of this feature shipped two defects that only a real machine
# showed. Both are pinned here.

def test_a_terminal_notifier_too_old_to_click_is_not_called_clickable(on, run_spy,
                                                                      monkeypatch):
    """terminal-notifier 2.0.0 posts the banner and silently swallows the
    click: its activation rides the NSUserNotification relaunch path, which
    macOS 26 does not deliver. Measured on 26.3.1, where `-execute` never
    ran. Claiming `clickable` for it is the dead control the repo forbids.
    """
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/opt/homebrew/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (2, 0, 0))
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")

    cap = dn.capability()
    assert cap["can_notify"] is True
    assert cap["clickable"] is False
    assert "upgrade" in cap["reason"]

    # And it must not be handed a -open it cannot honour: the banner goes out
    # through osascript instead, so the person still learns about the agent.
    assert dn.notify("t", "m", url=_URL) is True
    assert run_spy[-1][0].endswith("osascript")
    assert not any("-open" in a for a in run_spy[-1])


def test_a_refused_terminal_notifier_still_gets_a_banner_out(on, monkeypatch, caplog):
    """terminal-notifier 3 exits non-zero when the user has not allowed it to
    post notifications ("Notifications are not allowed for this application").
    Returning that failure meant NO alert at all, which is worse than the
    unclickable banner this feature replaced. It must fall through.
    """
    monkeypatch.setattr(dn, "_warned_unclickable", False)
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/opt/homebrew/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    seen = []

    def fake_run(argv, **kw):
        seen.append(list(argv))
        if argv[0].endswith("terminal-notifier"):
            return subprocess.CompletedProcess(
                argv, 3, stdout=b"",
                stderr=b"Could not request notification permission: "
                       b"Notifications are not allowed for this application\n")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dn.subprocess, "run", fake_run)
    with caplog.at_level("WARNING", logger="clawmetry.desktop_notify"):
        assert dn.notify("t", "m", url=_URL) is True, \
            "an unauthorised helper must never silence the alert"
    assert seen[0][0].endswith("terminal-notifier")
    assert seen[-1][0].endswith("osascript")
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "Notifications are not allowed" in said
    assert "System Settings" in said


def test_the_version_probe_reads_what_the_binary_reports(monkeypatch):
    dn._tn_versions.clear()
    monkeypatch.setattr(
        dn.subprocess, "run",
        lambda a, **kw: subprocess.CompletedProcess(
            a, 0, stdout=b"terminal-notifier (3.1.0) is a command-line tool\n", stderr=b""))
    assert dn._macos_notifier_version("/x/tn") == (3, 1, 0)
    # Cached: a second call must not shell out again.
    monkeypatch.setattr(dn.subprocess, "run",
                        lambda a, **kw: (_ for _ in ()).throw(AssertionError("re-probed")))
    assert dn._macos_notifier_version("/x/tn") == (3, 1, 0)

    dn._tn_versions.clear()
    monkeypatch.setattr(
        dn.subprocess, "run",
        lambda a, **kw: subprocess.CompletedProcess(
            a, 0, stdout=b"terminal-notifier (2.0.0) is a command-line tool\n", stderr=b""))
    assert dn._macos_notifier_version("/x/tn") == (2, 0, 0)
    assert dn._macos_notifier_version("/x/tn") < dn._MIN_CLICKABLE_TN


def test_an_unreadable_version_does_not_cost_the_notification(on, run_spy, monkeypatch):
    dn._tn_versions.clear()
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/x/tn")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    monkeypatch.setattr(dn.subprocess, "run",
                        lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=b"??", stderr=b""))
    assert dn._macos_notifier_version("/x/tn") == ()
    assert dn.notify("t", "m", url=_URL) is True


def test_capability_stops_advertising_a_click_the_machine_refused(on, monkeypatch):
    """Once terminal-notifier has actually refused, the capability report has
    to say so. Version alone is not enough: a current build with no
    notification permission still cannot deliver a click."""
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/x/tn")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    monkeypatch.setattr(dn, "_tn_refusal", {"reason": ""})
    assert dn.capability()["clickable"] is True

    monkeypatch.setattr(
        dn, "_tn_refusal",
        {"reason": "Notifications are not allowed for this application"})
    cap = dn.capability()
    assert cap["clickable"] is False
    assert "System Settings" in cap["reason"]


# ── The first-run permission prompt a plain CLI cannot raise ───────────────

@pytest.mark.skipif(sys.platform == "win32", reason="POSIX path semantics")
def test_the_app_bundle_is_found_behind_a_homebrew_wrapper(tmp_path):
    """A notification is attributed to an application, so terminal-notifier
    lives in a bundle, but Homebrew puts a shell wrapper on PATH. Opening the
    wrapper would register nothing.

    Skipped on Windows rather than made portable: the resolver matches an
    absolute POSIX path inside a shell wrapper, and a fake bundle built from
    a Windows tmp_path has backslashes no real Homebrew wrapper ever
    contains. The function it covers only ever runs on darwin, so a Windows
    run would be testing the fixture, not the product.
    """
    app = tmp_path / "Cellar" / "terminal-notifier" / "3.1.0" / "terminal-notifier.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    binary = app / "Contents" / "MacOS" / "terminal-notifier"
    binary.write_text("#!/bin/sh\n")

    # a) already inside the bundle
    assert dn._macos_notifier_app(str(binary)) == str(app)

    # b) the Homebrew wrapper, which only names the real binary
    wrapper = tmp_path / "bin" / "terminal-notifier"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text('#!/bin/bash\nexec "%s" "$@"\n' % binary)
    assert dn._macos_notifier_app(str(wrapper)) == str(app)

    # c) the Cellar layout: <version>/bin/tn beside <version>/terminal-notifier.app
    sibling_bin = app.parent / "bin" / "terminal-notifier"
    sibling_bin.parent.mkdir(parents=True)
    sibling_bin.write_bytes(b"\x00" * 10)
    assert dn._macos_notifier_app(str(sibling_bin)) == str(app)

    assert dn._macos_notifier_app(str(tmp_path / "nope")) == ""


def test_a_refused_notifier_asks_macos_for_permission_once(on, monkeypatch, caplog):
    """terminal-notifier run as a plain command cannot raise its own
    permission prompt; it just reports that notifications are not allowed.
    Only a LaunchServices start can ask, so a refusal triggers exactly one.
    """
    monkeypatch.setattr(dn, "_warned_unclickable", False)
    monkeypatch.setattr(dn, "_permission_asked", {"done": False})
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "/brew/bin/terminal-notifier")
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))
    monkeypatch.setattr(dn, "_macos_notifier_app", lambda p: "/brew/tn.app")
    monkeypatch.setattr(dn.os.path, "isfile", lambda p: True)
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    seen = []

    def fake_run(argv, **kw):
        seen.append(list(argv))
        if argv[0].endswith("terminal-notifier"):
            return subprocess.CompletedProcess(
                argv, 3, stdout=b"",
                stderr=b"Notifications are not allowed for this application\n")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dn.subprocess, "run", fake_run)
    with caplog.at_level("WARNING", logger="clawmetry.desktop_notify"):
        assert dn.notify("t", "m", url=_URL) is True

    opens = [a for a in seen if a[0] == "/usr/bin/open"]
    assert len(opens) == 1, "asked exactly once"
    assert "-g" in opens[0], "must not steal focus from the person's work"
    assert opens[0][opens[0].index("-a") + 1] == "/brew/tn.app"
    # The launch is a request for permission, NOT this incident's delivery:
    # `open` returns as soon as the app starts and the prompt may be
    # unanswered, so the banner still has to go out.
    assert seen[-1][0].endswith("osascript")
    assert "permission" in " ".join(r.getMessage() for r in caplog.records)

    # A second incident in the same process must not re-ask.
    monkeypatch.setattr(dn, "_warned_unclickable", False)
    seen.clear()
    dn.notify("t", "m", url=_URL)
    assert [a for a in seen if a[0] == "/usr/bin/open"] == []


# ── The two backends nobody here can click by hand ──────────────────────────
#
# Every test above drives its platform through a fake ``subprocess.run``,
# which proves the argv we build and nothing about what the real tools do
# with it. These two close that gap as far as a mac can: one parses the toast
# we would hand Windows, the other runs the Linux round trip through real
# processes.


def test_the_windows_toast_is_well_formed_xml_even_for_hostile_text(
    on, run_spy, monkeypatch
):
    """A malformed toast is not an error on Windows - it simply never shows.

    The sibling tests assert on substrings, which stay happy for XML no
    parser would accept. Parse it instead, with an incident title that is
    itself a closing-tag soup plus a ``]]>`` and a second ``<toast>`` that
    tries to supply its own ``launch``.
    """
    monkeypatch.setattr(dn.sys, "platform", "win32")
    monkeypatch.setattr(dn, "_windows_powershell", lambda: r"C:\ps\powershell.exe")

    import xml.etree.ElementTree as ET

    hostile = (
        '38 files <&> "quoted" ]]> </text></binding></visual></toast>'
        '<toast launch="evil://x">'
    )
    assert dn.notify(hostile, hostile, url=_URL) is True

    argv = run_spy[0]
    script = base64.b64decode(
        argv[argv.index("-EncodedCommand") + 1]).decode("utf-16-le")
    xml = base64.b64decode(
        script.split("FromBase64String('")[1].split("'")[0]).decode("utf-8")

    root = ET.fromstring(xml)  # the assertion: Windows can parse this at all
    assert root.tag == "toast"
    # The click target is ours, in full, and the forged one never lands.
    assert root.get("launch") == _URL
    assert root.get("activationType") == "protocol"
    assert "evil://x" not in [el.get("launch") for el in root.iter()]
    # The incident survives as text content, never as structure.
    texts = [t.text for t in root.iter("text")]
    assert texts and all(t == hostile for t in texts)


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell")
def test_linux_click_opens_the_url_through_real_processes(on, monkeypatch, tmp_path):
    """The Linux half end to end with no mock in the path.

    ``_wait_for_click`` has to spawn a real ``notify-send``, read the action
    key off its stdout and hand the URL to a real ``xdg-open``. A stubbed
    ``subprocess.run`` cannot show that the output parsing matches what
    libnotify prints, nor that the deep link survives the trip - and the
    session id lives in the URL *fragment*, which is the part a sloppy
    hand-off drops.
    """
    opened = tmp_path / "opened.txt"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "notify-send").write_text("#!/bin/sh\necho default\n")
    (bindir / "xdg-open").write_text(
        '#!/bin/sh\nprintf %%s "$1" > "%s"\n' % opened)
    for tool in ("notify-send", "xdg-open"):
        (bindir / tool).chmod(0o755)

    monkeypatch.setattr(dn.sys, "platform", "linux")
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])

    dn._wait_for_click(
        [str(bindir / "notify-send"), "-A", "default=Open", "t", "m"], _URL)

    assert opened.read_text() == _URL
    assert "#session=" in opened.read_text()


# ── Saying it before it breaks ──────────────────────────────────────────────


def _mac_with_notifier(monkeypatch, diagnose_out, tmp_path):
    """A darwin with a v3 notifier whose -diagnose prints `diagnose_out`."""
    notifier = tmp_path / "terminal-notifier"
    notifier.write_text("")
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: str(notifier))
    monkeypatch.setattr(dn, "_macos_notifier_version", lambda p: (3, 1, 0))

    def fake_run(argv, **kw):
        if "-diagnose" in argv:
            return subprocess.CompletedProcess(
                argv, 0, stdout=diagnose_out.encode(), stderr=b"")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(dn.subprocess, "run", fake_run)
    return str(notifier)


def test_a_mac_that_denied_notifications_is_not_called_clickable(
    on, monkeypatch, tmp_path
):
    """The report must not be optimistic until something breaks.

    Nothing has been refused yet on this machine - no incident has been sent.
    But macOS has already decided it will refuse, and terminal-notifier will
    say so if asked. Without asking, `capability()` answers `clickable: true`
    and the first urgent incident is what discovers the truth, which is the
    failure mode this whole module exists to remove.
    """
    _mac_with_notifier(
        monkeypatch,
        "terminal-notifier 3.1.0\n  authorization       denied\n",
        tmp_path,
    )
    cap = dn.capability()
    assert cap["can_notify"] is True, "a banner still goes out"
    assert cap["clickable"] is False
    assert "denied" in cap["reason"]
    assert "System Settings" in cap["reason"]


def test_an_unaskable_notifier_keeps_the_benefit_of_the_doubt(
    on, monkeypatch, tmp_path
):
    """`-diagnose` arrived in 3.1; 3.0 posts and clicks perfectly well.

    An unreadable answer is not a denial. Condemning every build that cannot
    answer would report `clickable: false` on a Mac where the click works,
    which is the same dishonesty pointed the other way.
    """
    _mac_with_notifier(monkeypatch, "unrecognised option: -diagnose", tmp_path)
    cap = dn.capability()
    assert cap["clickable"] is True
    assert cap["mechanism"] == "terminal-notifier"


def test_the_authorization_probe_never_costs_a_notification(
    on, monkeypatch, tmp_path
):
    """A probe that throws must not take the alert down with it."""
    _mac_with_notifier(monkeypatch, "", tmp_path)

    def boom(argv, **kw):
        raise OSError("probe exploded")

    monkeypatch.setattr(dn.subprocess, "run", boom)
    assert dn._macos_notifier_authorization("/x/terminal-notifier") == ""
    assert dn.capability()["clickable"] is True


@pytest.mark.skipif(sys.platform != "win32", reason="needs a real Windows host")
def test_windows_finds_a_real_powershell_on_a_real_windows_host():
    """The one claim only a Windows runner can settle.

    Everything else about the Windows path is checked with a monkeypatched
    sys.platform, which proves the argv we build and nothing about whether
    the host can run it. If this resolver comes back empty on an ordinary
    Windows install, every Windows user is back to the silence this module
    was written to end, and no mocked test would ever say so.
    """
    shell = dn._windows_powershell()
    assert shell, "no Windows PowerShell found on a Windows host"
    assert os.path.isfile(shell)
    assert shell.lower().endswith("powershell.exe")
    # pwsh (PowerShell 7) is present on GitHub's runners and must never win:
    # it does not project the WinRT namespaces the toast script needs.
    assert "powershell\\7" not in shell.lower()

    cap = dn.capability()
    assert cap["mechanism"] == "windows-toast"
    assert cap["can_notify"] is True and cap["clickable"] is True


def test_osascript_terminates_options_before_leading_dash_title(on, run_spy, monkeypatch):
    """A title starting with '-' (e.g. '-e' or '--force') must not be parsed
    as an osascript flag."""
    monkeypatch.setattr(dn.sys, "platform", "darwin")
    monkeypatch.setattr(dn, "_macos_notifier", lambda: "")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/osascript")
    assert dn.notify("-e", "body text", url=_URL) is True
    argv = run_spy[0]
    assert argv[-3:] == ["--", "-e", "body text"]


def test_linux_notify_send_terminates_options_before_leading_dash_title(on, run_spy, monkeypatch):
    """Both action and plain notify-send paths must pass '--' before title/message
    so leading-dash titles are not parsed as CLI options."""
    monkeypatch.setattr(dn.sys, "platform", "linux")
    monkeypatch.setattr(dn.shutil, "which", lambda n: "/usr/bin/notify-send")

    # Plain path (no --action support)
    monkeypatch.setattr(dn, "_notify_send_supports_actions", lambda p: False)
    assert dn.notify("--force push blocked", "details", url=_URL) is True
    assert run_spy[0][-3:] == ["--", "--force push blocked", "details"]

    # Action path (-A default=Open)
    started = {}

    class _Thread:
        def __init__(self, target=None, args=(), **kw):
            started["args"] = args

        def start(self):
            started["started"] = True

    monkeypatch.setattr(dn, "_notify_send_supports_actions", lambda p: True)
    monkeypatch.setattr(dn.threading, "Thread", _Thread)
    assert dn.notify("-rf blocked", "details", url=_URL) is True
    assert started["started"] is True
    assert started["args"][0][-3:] == ["--", "-rf blocked", "details"]


def test_windows_toast_xml_strips_xml10_illegal_control_chars(on, run_spy, monkeypatch):
    """ANSI escapes or NUL/control bytes in incident text must be stripped so
    Windows XmlDocument.LoadXml does not reject the toast as malformed XML."""
    import xml.etree.ElementTree as ET

    monkeypatch.setattr(dn.sys, "platform", "win32")
    monkeypatch.setattr(dn, "_windows_powershell", lambda: r"C:\ps\powershell.exe")
    title = "\x1b[31mCRITICAL\x1b[0m\x00\x07"
    message = "line1\tcol2\nline2\x0c\x1f"
    assert dn.notify(title, message, url=_URL) is True

    argv = run_spy[0]
    script = base64.b64decode(
        argv[argv.index("-EncodedCommand") + 1]).decode("utf-16-le")
    xml = base64.b64decode(
        script.split("FromBase64String('")[1].split("'")[0]).decode("utf-8")

    root = ET.fromstring(xml)
    texts = [t.text for t in root.iter("text")]
    assert texts == ["[31mCRITICAL[0m", "line1\tcol2\nline2"]


def test_linux_opener_falls_back_to_gio_when_xdg_open_exits_nonzero(monkeypatch):
    """If xdg-open exits non-zero, _open_url_linux must try gio open instead
    of stopping immediately."""
    monkeypatch.setattr(
        dn.shutil, "which",
        lambda n: f"/usr/bin/{n}" if n in ("xdg-open", "gio") else None,
    )
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        rc = 4 if argv[0].endswith("xdg-open") else 0
        return subprocess.CompletedProcess(argv, rc, stdout=b"", stderr=b"")

    monkeypatch.setattr(dn.subprocess, "run", fake_run)
    dn._open_url_linux(_URL)
    assert calls == [["/usr/bin/xdg-open", _URL], ["/usr/bin/gio", "open", _URL]]


def test_macos_capability_recovers_after_terminal_notifier_succeeds(
    on, monkeypatch, tmp_path
):
    """Once terminal-notifier succeeds, a previously cached negative
    -diagnose authorization state must not keep capability() stuck at
    clickable=False."""
    notifier = _mac_with_notifier(
        monkeypatch,
        "terminal-notifier 3.1.0\n  authorization       notDetermined\n",
        tmp_path,
    )
    assert dn.capability()["clickable"] is False
    assert dn._tn_authorization[notifier] == "notDetermined"

    assert dn.notify("t", "m", url=_URL) is True
    cap = dn.capability()
    assert cap["clickable"] is True
    assert cap["mechanism"] == "terminal-notifier"


@pytest.mark.parametrize("raw,expected", [
    ("", 1800),
    ("not-a-number", 1800),
    ("0", 1800),
    ("-5", 1800),
    ("42", 42),
])
def test_invalid_linux_action_timeout_env_falls_back_to_default(raw, expected):
    """Bad or non-positive CLAWMETRY_NOTIFY_ACTION_WAIT values must not crash
    module import."""
    env = dict(os.environ)
    env["CLAWMETRY_NOTIFY_ACTION_WAIT"] = raw
    env["PYTHONPATH"] = _REPO_ROOT + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    proc = subprocess.run(
        [sys.executable, "-c",
         "from clawmetry import desktop_notify as dn; print(dn._LINUX_ACTION_TIMEOUT)"],
        check=False, env=env, capture_output=True, text=True, timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert int(proc.stdout.strip()) == expected
