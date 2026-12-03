"""The last two `urlopen` sites screen their base before the request.

These are the two findings #6839's "what is left in this class" note named
as wanting their own read, and they are the last two `B310` outside
`local_store.py`'s `B608` block:

* ``clawmetry/pr_provenance.py::upsert_pr_comment`` -- builds every URL from
  ``api_url``, which ``pr_provenance_cli`` passes as
  ``os.environ.get("GITHUB_API_URL") or "https://api.github.com"``. On a
  GitHub Enterprise Server runner that variable points at the enterprise
  API, so the scheme is CI environment configuration, not a literal.

* ``clawmetry/secure.py::_http_get`` -- a third origin, different from both
  the literal and the operator-config cases already screened. Only the
  first of its three callers passes a literal (``_API_LATEST``). The other
  two pass ``browser_download_url`` values read out of the numbat release
  JSON, so the scheme is a field of a third-party API response.

Why each one matters, stated precisely rather than asserted:

``urllib.request.urlopen`` opens ``file://`` and ``ftp://`` as well as HTTP,
and it serves a ``file://`` URL *even when the Request carries a data=
body* -- so a ``file://`` base does not make these calls fail, it makes them
answer with the contents of a local path.

For ``_http_get`` the fetch to look at twice is ``checksums.txt``, because
its bytes ARE the expected hash that ``install_numbat`` verifies every other
download against. It sits UPSTREAM of that SHA-256 comparison and is not
covered by it, unlike the asset fetch, where a swapped body is caught.

For ``upsert_pr_comment`` the guard screens the scheme CLASS only. ``http://``
stays allowed deliberately (url_guard carries the scheme half of the policy,
and a self-hosted GHES reached over http is a real setup), so this is NOT a
test that the Bearer token travels over TLS -- and no assertion here should
be read as claiming that.

Written against the two real entry points rather than against
``url_guard.is_http_url``, for the reason ``tests/test_webhook_scheme_guard.py``
gives: the predicate was never wrong, the gap was that nothing invoked it. A
test that only exercised the predicate would still pass on the day someone
deletes the call.

One trap this file is shaped around: ``upsert_pr_comment`` documents that it
never raises, and it swallows everything into
``{"ok": False, "error": ...}``. A refused *transport* therefore produces the
same ``ok: False`` shape as a refused *scheme*, so "returns ok: False" proves
nothing on its own. Every negative case here asserts BOTH the exact guard
message AND that ``urlopen`` was never reached.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import clawmetry.pr_provenance as pp  # noqa: E402
import clawmetry.secure as secure  # noqa: E402
from clawmetry import url_guard  # noqa: E402

# Schemes urlopen will happily open.
BAD_SCHEME_BASES = [
    "file:///etc/passwd",
    "file://localhost/etc/passwd",
    "ftp://example.invalid",
    "ftps://example.invalid",
    "gopher://example.invalid",
    "data:text/plain,x",
]

# Not a usable HTTP endpoint either: empty, whitespace-only, and an http URL
# that parses but names no host.
NON_ENDPOINT_BASES = [
    "",
    "   ",
    "http:///no-host",
]

GOOD_BASES = [
    "https://api.github.com",
    "https://ghe.example.com/api/v3",
    "http://ghe.internal.example",
]

PP_GUARD_ERROR = "configured GitHub API base is not an http(s) URL"
SECURE_GUARD_ERROR = "numbat release URL is not an http(s) URL"


# ── shared: a urlopen that must never be reached ───────────────────────────

class _Tripwire:
    """Records every urlopen attempt and refuses it.

    The guard's contract is that it runs BEFORE the request is built, so a
    reached urlopen is a failure however the caller then reports it.
    """

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, req, *a, **kw):
        self.urls.append(getattr(req, "full_url", str(req)))
        raise AssertionError(
            "urlopen was reached: the scheme guard did not run first"
        )


@pytest.fixture()
def tripwire(monkeypatch):
    import urllib.request

    tw = _Tripwire()
    monkeypatch.setattr(urllib.request, "urlopen", tw)
    return tw


# ── a urlopen that answers, for the positive cases ────────────────────────

class _Resp:
    def __init__(self, payload: bytes, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Recorder:
    """A urlopen that records URLs and replays canned GitHub API answers."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, req, *a, **kw):
        url = getattr(req, "full_url", str(req))
        self.urls.append(url)
        if url.endswith("/user"):
            return _Resp(json.dumps({"login": "cm-bot"}).encode())
        if "/comments" in url:
            # No existing comment, so upsert takes the create path.
            if getattr(req, "method", "GET") == "GET":
                return _Resp(b"[]")
            return _Resp(json.dumps({"id": 4242}).encode())
        return _Resp(b"{}")


# ── pr_provenance.upsert_pr_comment ───────────────────────────────────────

def _upsert(api_url: str):
    return pp.upsert_pr_comment(
        repository="acme/demo", pr_number=7, token="t",
        body="x " + pp.COMMENT_MARKER, api_url=api_url,
    )


@pytest.mark.parametrize("base", BAD_SCHEME_BASES + NON_ENDPOINT_BASES)
def test_upsert_pr_comment_refuses_non_http_base(base, tripwire):
    res = _upsert(base)
    assert res["ok"] is False
    # The exact guard message, not merely `ok: False` -- a refused transport
    # produces that shape too (see this file's docstring).
    assert res["error"] == PP_GUARD_ERROR, res
    assert tripwire.urls == [], f"request was built for {base!r}"


@pytest.mark.parametrize("base", GOOD_BASES)
def test_upsert_pr_comment_still_posts_over_http(base, monkeypatch):
    """The guard must not be a blanket refusal.

    Without this, replacing the predicate with `return False` would leave
    every negative case above passing.
    """
    import urllib.request

    rec = _Recorder()
    monkeypatch.setattr(urllib.request, "urlopen", rec)
    res = _upsert(base)
    assert res["ok"] is True, res
    assert res["action"] == "created"
    assert rec.urls, "no request was made for a good base"
    assert all(u.startswith(base.rstrip("/")) for u in rec.urls), rec.urls


def test_upsert_pr_comment_screens_before_the_trailing_slash_strip():
    """`base` is `api_url.rstrip("/")`, so the screened value is the one the
    URLs are actually built from."""
    assert url_guard.is_http_url("https://api.github.com/".rstrip("/"))
    assert not url_guard.is_http_url("file:///tmp/x".rstrip("/"))


def test_upsert_pr_comment_guard_covers_every_call_site():
    """Screening `base` once covers all four `_call` sites.

    Each builds its URL as f"{base}/..." and appending a path cannot change
    a URL's scheme, so a fifth site added later inherits the check rather
    than having to remember it. Pinned by reading the source: if someone
    introduces a `_call` whose URL is NOT built from `base`, this fails.
    """
    src = Path(pp.__file__).read_text(encoding="utf-8")
    start = src.index("def upsert_pr_comment(")
    end = src.index("\n# ── git + store", start)
    body = src[start:end]
    calls = [ln.strip() for ln in body.splitlines() if "_call(" in ln and "def _call" not in ln]
    assert calls, "no _call sites found -- did the function move?"
    joined = " ".join(calls)
    # Every _call URL is an f-string anchored on {base}.
    assert joined.count("_call(") == joined.count("{base}"), calls


# ── secure._http_get ──────────────────────────────────────────────────────

@pytest.mark.parametrize("url", BAD_SCHEME_BASES + NON_ENDPOINT_BASES)
def test_http_get_refuses_non_http_url(url, tripwire):
    with pytest.raises(RuntimeError) as exc:
        secure._http_get(url)
    assert str(exc.value) == SECURE_GUARD_ERROR
    assert tripwire.urls == [], f"request was built for {url!r}"


def test_http_get_refusal_names_no_path(tripwire):
    """A misconfigured file:// URL is not echoed back into the operator's
    terminal or logs."""
    with pytest.raises(RuntimeError) as exc:
        secure._http_get("file:///home/someone/.ssh/id_rsa")
    assert "id_rsa" not in str(exc.value)
    assert ".ssh" not in str(exc.value)


def test_http_get_still_fetches_over_http(monkeypatch):
    """The positive half: a good URL reaches urlopen and its bytes return."""
    import urllib.request

    seen: list[str] = []

    def _ok(req, *a, **kw):
        seen.append(getattr(req, "full_url", str(req)))
        return _Resp(b"payload-bytes")

    monkeypatch.setattr(urllib.request, "urlopen", _ok)
    assert secure._http_get("https://api.github.com/x") == b"payload-bytes"
    assert seen == ["https://api.github.com/x"]


def test_api_latest_literal_is_itself_http():
    """The one caller that passes a literal must not be refused by the guard
    it now goes through."""
    assert url_guard.is_http_url(secure._API_LATEST)


# ── secure.install_numbat: the release JSON is the untrusted origin ───────

def _release_json(asset: str, *, asset_url: str, sums_url: str) -> bytes:
    return json.dumps({
        "tag_name": "v1.2.3",
        "assets": [
            {"name": asset, "browser_download_url": asset_url},
            {"name": "checksums.txt", "browser_download_url": sums_url},
        ],
    }).encode()


@pytest.fixture()
def no_managed_numbat(monkeypatch, tmp_path):
    """install_numbat returns early if numbat is already present."""
    monkeypatch.setattr(secure, "find_numbat", lambda: None)
    monkeypatch.setattr(secure, "BIN_DIR", tmp_path / "bin")
    return tmp_path


def test_install_numbat_refuses_a_file_checksums_url(no_managed_numbat, monkeypatch):
    """The end-to-end case the guard exists for.

    A release JSON whose `checksums.txt` asset points at a local path is the
    one that matters: those bytes become the expected hash, so this fetch is
    upstream of the SHA-256 comparison and is not protected by it.
    """
    import urllib.request

    asset = secure.release_asset_name("v1.2.3")
    opened: list[str] = []

    def _fake(req, *a, **kw):
        url = getattr(req, "full_url", str(req))
        opened.append(url)
        if url == secure._API_LATEST:
            return _Resp(_release_json(
                asset,
                asset_url="https://example.com/" + asset,
                sums_url="file:///tmp/attacker-checksums.txt",
            ))
        raise AssertionError(f"unexpected fetch: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    with pytest.raises(RuntimeError) as exc:
        secure.install_numbat(force=True)
    assert str(exc.value) == SECURE_GUARD_ERROR
    # The release JSON was read (that URL is the literal); the file:// one
    # was refused before any request was built for it.
    assert opened == [secure._API_LATEST], opened


def test_install_numbat_refuses_a_file_asset_url(no_managed_numbat, monkeypatch):
    """The asset fetch is screened too, even though a swapped body would
    later fail the checksum: the guard removes the local-file READ, which
    happens before any comparison."""
    import urllib.request

    asset = secure.release_asset_name("v1.2.3")
    good_sums = "0" * 64 + "  " + asset + "\n"
    opened: list[str] = []

    def _fake(req, *a, **kw):
        url = getattr(req, "full_url", str(req))
        opened.append(url)
        if url == secure._API_LATEST:
            return _Resp(_release_json(
                asset,
                asset_url="file:///etc/passwd",
                sums_url="https://example.com/checksums.txt",
            ))
        if url.endswith("checksums.txt"):
            return _Resp(good_sums.encode())
        raise AssertionError(f"unexpected fetch: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake)
    with pytest.raises(RuntimeError) as exc:
        secure.install_numbat(force=True)
    assert str(exc.value) == SECURE_GUARD_ERROR
    assert "file:///etc/passwd" not in opened


def test_cmd_enable_reports_the_refusal_as_an_install_failure(
        no_managed_numbat, monkeypatch, capsys):
    """The refusal reaches the operator through the path that already
    existed, and leaves the machine untouched."""
    monkeypatch.setattr(
        secure, "install_numbat",
        lambda **kw: (_ for _ in ()).throw(RuntimeError(SECURE_GUARD_ERROR)),
    )
    ran: list = []
    monkeypatch.setattr(secure.subprocess, "run",
                        lambda *a, **kw: ran.append(a) or None)

    class _Args:
        yes = True
        emit_all = False
        reinstall = False
        port = 8900

    rc = secure.cmd_enable(_Args())
    out = capsys.readouterr().out
    assert rc == 1
    assert SECURE_GUARD_ERROR in out
    assert ran == [], "hook install ran despite a refused download"


# ── the predicate the two guards share ────────────────────────────────────

@pytest.mark.parametrize("url", BAD_SCHEME_BASES + NON_ENDPOINT_BASES)
def test_predicate_rejects(url):
    assert url_guard.is_http_url(url) is False


@pytest.mark.parametrize("url", GOOD_BASES)
def test_predicate_accepts(url):
    assert url_guard.is_http_url(url) is True
