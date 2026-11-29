#!/usr/bin/env python3
"""Vendor Google Fonts into the repo so no page load contacts a third party.

Why this exists
---------------
A ``<link href="https://fonts.googleapis.com/...">`` in a served page is three
separate problems for an enterprise deployment:

1. **Air-gap.** A self-hosted install with no egress renders in a fallback
   face, or blocks on the request until it times out.
2. **Privacy.** The request discloses the viewer's IP address and User-Agent
   to a third-party processor on every page load. In the EU this has been
   found to need a legal basis the deployment does not have.
3. **Review.** "Which third parties does your dashboard contact?" is question
   one of every vendor security review. The only good answer is "none".

So we fetch the CSS once, download every ``woff2`` subset, deduplicate them by
content hash (Google serves one variable file per subset, referenced from many
``@font-face`` rules), and emit a stylesheet pointing at local copies. The
``unicode-range`` descriptors are intersected with each font's actual cmap,
so a browser still downloads only the subsets it actually needs — a Latin-only viewer fetches
roughly 25 KB, not the whole set.

Usage
-----
    python3 scripts/vendor_fonts.py            # regenerate every font set
    python3 scripts/vendor_fonts.py --check    # verify checked-in output is current

``--check`` is what CI runs: it re-derives the stylesheet and fails if the
checked-in one drifted, so a hand-edit or a stale regeneration is caught.

It separates three outcomes, because only one of them is the contributor's to
fix: the upstream could not be reached (SKIP, unverified), the upstream answered
but left out a family the request asked for (SKIP, unverified -- regenerating
from such a reply would delete that family rather than repair anything), or the
upstream answered in full and the result differs (DRIFT, fails).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(REPO, "clawmetry", "static")

# Pretend to be a modern browser so the css2 API serves woff2 rather than the
# ttf fallback it hands to unrecognised clients.
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Each entry: the css2 request, where the woff2 files land, and where the
# generated stylesheet is written. ``rel`` is the path from the stylesheet to
# the font directory, baked into the src: url().
FONT_SETS = [
    {
        "name": "dashboard",
        "url": (
            "https://fonts.googleapis.com/css2"
            "?family=Manrope:wght@400;500;600;700;800"
            "&family=Noto+Sans+Arabic:wght@400;500;700"
            "&family=Noto+Sans+Hebrew:wght@400;500;700"
            "&display=swap"
        ),
        "fonts_dir": os.path.join(STATIC, "fonts"),
        "css_path": os.path.join(STATIC, "css", "fonts.css"),
        "rel": "../fonts",
        "note": "Manrope (UI) + Noto Sans Arabic/Hebrew (RTL locales).",
    },
    {
        "name": "v2",
        "url": (
            "https://fonts.googleapis.com/css2"
            "?family=Instrument+Serif:ital@0;1"
            "&family=JetBrains+Mono:wght@400;500;600"
            "&family=Space+Grotesk:wght@300;400;500;600;700"
            "&display=swap"
        ),
        # Source of truth is frontend/public/: vite.config.ts sets
        # emptyOutDir=true, so anything written straight into dist/ is deleted
        # by the next `npm run build`. Vite copies publicDir verbatim into the
        # bundle root, which is where the Flask catch-all looks for it.
        "fonts_dir": os.path.join(REPO, "frontend", "public", "fonts"),
        "css_path": os.path.join(REPO, "frontend", "public", "fonts.css"),
        "rel": "fonts",
        # The checked-in bundle has to work without a rebuild, so mirror there
        # too. Both copies are byte-identical and both are verified by --check.
        "mirror_dir": os.path.join(STATIC, "v2", "dist"),
        "note": "Instrument Serif + JetBrains Mono + Space Grotesk (v2 preview UI).",
    },
]

_BLOCK_RE = re.compile(r"/\*\s*([a-z-]+)\s*\*/\s*@font-face\s*\{(.*?)\}", re.S)


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    # Some Python builds ship without a usable CA bundle; fall back to certifi
    # when it is importable rather than disabling verification.
    ctx = ssl.create_default_context()
    try:
        import certifi  # noqa: F401

        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    # bandit B310: the two call sites pass either the in-file css2 literal or a
    # `url` that `_parse` accepted, and that regex only matches
    # r"url\((https://[^)]+\.woff2)\)" -- an https literal prefix -- so a
    # tampered stylesheet cannot name a file:/ftp:/data: target.
    with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:  # nosec B310 - _parse pins https
        return resp.read()


def _parse(css: str) -> list[dict]:
    """Pull the fields we care about out of each @font-face block."""
    out = []
    for subset, body in _BLOCK_RE.findall(css):
        def grab(pattern: str, default: str = "") -> str:
            m = re.search(pattern, body)
            return m.group(1).strip() if m else default

        url = grab(r"url\((https://[^)]+\.woff2)\)")
        if not url:
            # Non-woff2 fallback block — we only vendor woff2.
            continue
        out.append(
            {
                "subset": subset,
                "family": grab(r"font-family:\s*'([^']+)'"),
                "weight": grab(r"font-weight:\s*([^;]+)", "400"),
                "style": grab(r"font-style:\s*(\w+)", "normal"),
                "range": grab(r"unicode-range:\s*([^;]+);"),
                "url": url,
            }
        )
    return out



class FontDataError(ValueError):
    """Downloaded font data or required decoder cannot be verified."""


class IncompleteFontSet(RuntimeError):
    """The css2 response omitted a family the request asked for.

    Distinct from ``FontDataError``: nothing we received is *wrong*, it is
    simply not all of it. The response is a perfectly valid stylesheet for the
    families it does carry, so neither ``_parse`` nor the block count notices.
    """


def _requested_families(url: str) -> list[str]:
    """The families a css2 request asks for, in request order.

    ``family=JetBrains+Mono:wght@400;500;600`` -> ``JetBrains Mono``. The part
    after the colon is the axis spec, not part of the name.
    """
    names: list[str] = []
    for raw in re.findall(r"[?&]family=([^&]+)", url):
        name = urllib.parse.unquote_plus(raw.split(":", 1)[0]).strip()
        if name and name not in names:
            names.append(name)
    return names


def _missing_families(url: str, blocks: list[dict]) -> list[str]:
    """Requested families that came back with no woff2 face at all.

    Google's css2 endpoint can serve a response that silently drops one whole
    family and still returns every face of the others. That is indistinguishable
    from drift to a byte comparison, and it is the more dangerous of the two
    readings: regenerating from such a response does not "repair" anything, it
    DELETES the dropped family's faces from the vendored set. The dashboard then
    renders in a system fallback, and the guarantee this script exists to make
    -- that no page load contacts a third party -- quietly covers less than the
    stylesheet claims.

    Observed on 2026-11-18: a css2 reply carrying Instrument Serif and Space
    Grotesk in full, and no JetBrains Mono at all. The checked-in stylesheet was
    correct; the response was not.
    """
    returned = {block["family"] for block in blocks}
    return [name for name in _requested_families(url) if name not in returned]


def _effective_range(raw: bytes, advertised: str) -> str:
    """CSS font matching uses the intersection of unicode-range and cmap.

    Google edges can advertise different unassigned points for identical
    binaries. Canonicalize the effective set, keeping every actual glyph.
    """
    try:
        from fontTools.ttLib import TTFont
        with TTFont(io.BytesIO(raw), lazy=True) as font:
            cmap = font.getBestCmap()
            if not cmap:
                raise FontDataError("font has no readable Unicode cmap")
            supported = {point for point, glyph in cmap.items() if glyph != ".notdef"}
    except Exception as exc:
        if isinstance(exc, FontDataError):
            raise
        raise FontDataError("cannot decode font cmap; install .github/requirements/fonts-check.txt") from exc
    if not advertised:
        raise FontDataError("font has no advertised Unicode range")
    spans = []
    try:
        for part in advertised.split(","):
            token = part.strip().upper()
            if not token.startswith("U+"):
                raise ValueError("invalid Unicode range")
            token = token[2:]
            if "?" in token:
                start, end = int(token.replace("?", "0"), 16), int(token.replace("?", "F"), 16)
            else:
                values = token.split("-")
                if len(values) > 2:
                    raise ValueError("invalid Unicode range")
                start, end = int(values[0], 16), int(values[-1], 16)
            if not 0 <= start <= end <= 0x10FFFF:
                raise ValueError("Unicode range out of bounds")
            spans.append((start, end))
    except ValueError as exc:
        raise FontDataError("invalid advertised Unicode range") from exc
    points = sorted(point for point in supported if any(lo <= point <= hi for lo, hi in spans))
    if not points:
        return ""
    merged = []
    lo = hi = points[0]
    for point in points[1:]:
        if point == hi + 1:
            hi = point
        else:
            merged.append((lo, hi))
            lo = hi = point
    merged.append((lo, hi))
    return ", ".join(f"U+{lo:04X}" if lo == hi else f"U+{lo:04X}-{hi:04X}" for lo, hi in merged)


def build(spec: dict) -> str:
    """Download + dedupe one font set. Returns the generated stylesheet text."""
    blocks = _parse(_fetch(spec["url"]).decode("utf-8"))
    if not blocks:
        raise SystemExit(f"{spec['name']}: no @font-face blocks parsed — API shape changed?")
    # Checked before anything is downloaded or written: an incomplete response
    # must not reach the drift comparison, and must never overwrite a font file.
    missing = _missing_families(spec["url"], blocks)
    if missing:
        raise IncompleteFontSet(
            f"no woff2 faces returned for {', '.join(missing)}"
        )

    os.makedirs(spec["fonts_dir"], exist_ok=True)
    by_hash: dict[str, str] = {}
    by_url: dict[str, bytes] = {}
    spec["_font_bytes_changed"] = False
    lines = [
        "/* ClawMetry — self-hosted webfonts. GENERATED, do not hand-edit.",
        f"   {spec['note']}",
        "   Regenerate: python3 scripts/vendor_fonts.py",
        "   Verified in CI: python3 scripts/vendor_fonts.py --check",
        "",
        "   Vendored so that no page load contacts a third party — required for",
        "   air-gapped installs, and so the answer to 'which third parties does",
        "   your dashboard contact?' stays 'none'. */",
        "",
    ]

    for b in blocks:
        slug = b["family"].lower().replace(" ", "-")
        if b["url"] not in by_url:
            by_url[b["url"]] = _fetch(b["url"])
        raw = by_url[b["url"]]
        digest = hashlib.sha256(raw).hexdigest()
        effective_range = _effective_range(raw, b["range"])
        if digest not in by_hash:
            filename = f"{slug}-{b['subset']}.woff2"
            n = 1
            while filename in by_hash.values():
                n += 1
                filename = f"{slug}-{b['subset']}-{n}.woff2"
            font_path = os.path.join(spec["fonts_dir"], filename)
            previous = None
            if os.path.exists(font_path):
                with open(font_path, "rb") as fh:
                    previous = fh.read()
            if previous != raw:
                spec["_font_bytes_changed"] = True
            with open(font_path, "wb") as fh:
                fh.write(raw)
            by_hash[digest] = filename
        filename = by_hash[digest]
        if not effective_range:
            # An empty effective face cannot match any text. Keep its byte
            # fingerprint without emitting a rule that expands coverage.
            lines += [f"/* font-sha256: {digest}; empty effective range for {b['family']} {b['style']} {b['weight']}. */", ""]
            continue
        lines += [
            f"/* font-sha256: {digest} */",
            "@font-face {",
            f"  font-family: '{b['family']}';",
            f"  font-style: {b['style']};",
            f"  font-weight: {b['weight']};",
            "  font-display: swap;",
            f"  src: url('{spec['rel']}/{filename}') format('woff2');",
        ]
        lines.append(f"  unicode-range: {effective_range};")
        lines += ["}", ""]

    return "\n".join(lines)


def _mirror(spec: dict, css_text: str) -> None:
    """Copy a font set into a second location (the checked-in v2 bundle)."""
    dest = spec.get("mirror_dir")
    if not dest:
        return
    dest_fonts = os.path.join(dest, os.path.basename(spec["fonts_dir"]))
    os.makedirs(dest_fonts, exist_ok=True)
    # Drop stale files so a removed subset does not linger in the mirror.
    keep = set(os.listdir(spec["fonts_dir"]))
    for stale in set(os.listdir(dest_fonts)) - keep:
        os.remove(os.path.join(dest_fonts, stale))
    for name in keep:
        with open(os.path.join(spec["fonts_dir"], name), "rb") as src:
            data = src.read()
        with open(os.path.join(dest_fonts, name), "wb") as out:
            out.write(data)
    with open(os.path.join(dest, os.path.basename(spec["css_path"])), "w", encoding="utf-8") as out:
        out.write(css_text)


def _mirror_is_current(spec: dict, css_text: str) -> bool:
    dest = spec.get("mirror_dir")
    if not dest:
        return True
    css_dest = os.path.join(dest, os.path.basename(spec["css_path"]))
    if not os.path.exists(css_dest):
        return False
    with open(css_dest, encoding="utf-8") as fh:
        if fh.read() != css_text:
            return False
    dest_fonts = os.path.join(dest, os.path.basename(spec["fonts_dir"]))
    if not os.path.isdir(dest_fonts):
        return False
    if set(os.listdir(dest_fonts)) != set(os.listdir(spec["fonts_dir"])):
        return False
    for name in os.listdir(spec["fonts_dir"]):
        with open(os.path.join(dest_fonts, name), "rb") as mirror, open(os.path.join(spec["fonts_dir"], name), "rb") as source:
            if mirror.read() != source.read():
                return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--check",
        action="store_true",
        help="verify the checked-in stylesheets match a fresh generation",
    )
    ap.add_argument("--only", help="limit to one font set by name")
    ap.add_argument(
        "--capture-drift", action="store_true",
        help="with --check, write the exact failed generation for CI evidence; still exit nonzero",
    )
    args = ap.parse_args()
    if args.capture_drift and not args.check:
        ap.error("--capture-drift requires --check")

    failed = False
    for spec in FONT_SETS:
        if args.only and spec["name"] != args.only:
            continue

        # In --check mode a failure to REACH the upstream API is not drift, and
        # must not be reported as one. The Google Fonts API is outside any
        # contributor's control: an outage, a slow response, or a change to the
        # CSS shape would fail this check on every PR with nothing anyone could
        # do to make it green. A check with no path to green teaches people
        # that red is normal, which is how the OpenSSF Scorecard job sat broken
        # for its entire life.
        #
        # This never hides real drift. It only distinguishes "could not verify"
        # from "verified and wrong". When the fetch succeeds and the content
        # differs, the DRIFT branch below still fails exactly as before.
        #
        # Generation mode deliberately keeps raising: you cannot write a
        # stylesheet you were unable to fetch, and failing loudly is correct
        # there. Mirrors the same posture scripts/verify_vendor.py already
        # takes for the npm registry.
        try:
            generated = build(spec)
        except BaseException as exc:  # noqa: BLE001 - includes SystemExit from _parse
            if isinstance(exc, KeyboardInterrupt):
                raise
            if not args.check:
                raise
            if isinstance(exc, FontDataError):
                print(f"DRIFT  {spec['name']}: downloaded font cannot be verified ({exc})")
                failed = True
                continue
            if isinstance(exc, IncompleteFontSet):
                print(f"SKIP   {spec['name']}: upstream response was incomplete ({exc})")
                print(
                    "       Treated as UNVERIFIED, not as drift. A family this "
                    "request asked for came back with no faces, so the "
                    "checked-in stylesheet cannot be compared against it -- and "
                    "regenerating would DELETE that family from the vendored "
                    "set rather than repair anything. Re-run when the API "
                    "returns the full set."
                )
                continue
            print(
                f"SKIP   {spec['name']}: could not reach or parse the upstream "
                f"font API ({type(exc).__name__}: {exc})"
            )
            print(
                "       Treated as UNVERIFIED, not as drift. Re-run when the "
                "API is reachable; if this persists the generator needs "
                "updating for a changed API shape."
            )
            continue

        path = spec["css_path"]
        if args.check:
            current = ""
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    current = fh.read()
            drifted = False
            if current != generated or spec.get("_font_bytes_changed"):
                print(f"DRIFT  {spec['name']}: {os.path.relpath(path, REPO)} is stale")
                print("       run: python3 scripts/vendor_fonts.py")
                failed = drifted = True
            elif not _mirror_is_current(spec, generated):
                print(f"DRIFT  {spec['name']}: mirror in {os.path.relpath(spec['mirror_dir'], REPO)} is stale")
                print("       run: python3 scripts/vendor_fonts.py")
                failed = drifted = True
            else:
                print(f"ok     {spec['name']}: {os.path.relpath(path, REPO)}")
            if drifted and args.capture_drift:
                # Preserve the generation that actually failed. A second API
                # request may hit another Google Fonts edge and return an
                # older response, making the uploaded repair misleading.
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(generated)
                _mirror(spec, generated)
                print(f"CAPTURE {spec['name']}: exact failed generation written; check remains failed")
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(generated)
            _mirror(spec, generated)
            count = len(os.listdir(spec["fonts_dir"]))
            size = sum(
                os.path.getsize(os.path.join(spec["fonts_dir"], f))
                for f in os.listdir(spec["fonts_dir"])
            )
            print(
                f"wrote  {spec['name']}: {os.path.relpath(path, REPO)} "
                f"({count} woff2, {size / 1024:.0f} KB)"
            )

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
