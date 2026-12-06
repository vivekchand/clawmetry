"""Bounded process evidence, separate from recorded session activity.

No process identities leave this module. Presence never means model work.
psutil process_iter(attrs=...) is shared across heartbeat and snapshot callers.
"""
from __future__ import annotations

import copy
import os
import re
import threading
import time

SUPPORTED = frozenset({'codex', 'claude_code', 'openclaw', 'cursor', 'devin'})
TTL = 30
MAX_PROCESSES = 10000
MAX_SCAN_SECONDS = 0.5
_lock = threading.Lock()
_cache = None


def _path(value):
    return str(value or '').replace('\\', '/').lower()


def _base(value):
    name = _path(value).rsplit('/', 1)[-1]
    return name[:-4] if name.endswith('.exe') else name


def identify(exe, argv):
    """Recognize executed identities, never arbitrary command-line substrings."""
    if not exe or not isinstance(argv, (list, tuple)) or not argv:
        return None
    path, base = _path(exe), _base(exe)
    args = [str(x) for x in argv[1:]]
    if any(x.startswith('--type=') for x in args):
        return None  # Electron helper, not the primary app.
    if base == 'node':
        if len(argv) == 1 and _base(argv[0]) == 'openclaw-gateway':
            return ('openclaw', 'service')
        # Only known, value-free/equal-form Node options may precede a script.
        # An eval string or a --require value must never become our script.
        i = 0
        while i < len(args) and args[i].startswith('-'):
            if args[i] in ('--no-warnings', '--enable-source-maps') or args[i].startswith('--max-old-space-size='):
                i += 1
            else:
                return None
        if i >= len(args):
            return None
        script = args[i]
        try:
            if (os.path.isabs(script) and _base(script) in ('openclaw', 'openclaw.mjs', 'claude', 'codex')
                    and not script.startswith(('//', '\\\\'))):
                script = os.path.realpath(script)
        except (OSError, ValueError):
            pass
        script = _path(script)
        args = args[i + 1:]
        if script.endswith(('/openclaw/dist/index.js', '/openclaw/openclaw.mjs')):
            return ('openclaw', 'service' if args[:1] == ['gateway'] else 'cli')
        if script.endswith('/@anthropic-ai/claude-code/cli.js'):
            return ('claude_code', 'cli')
        if script.endswith('/@openai/codex/bin/codex.js'):
            base = 'codex'
        else:
            return None
    if base == 'codex':
        if args[:1] in (['sandbox'], ['code-mode-host']):
            return None
        return ('codex', 'service' if args[:1] == ['app-server'] else 'cli')
    if base == 'claude':
        # Claude Desktop and Claude Code share a name on some platforms.
        if '/claude.app/' in path or '/anthropicclaude/' in path or path.endswith('/claude/claude.exe'):
            return None
        return ('claude_code', 'cli')
    if re.search(r'/\.local/share/claude/versions/\d[\w.+-]*$', path):
        return ('claude_code', 'cli')
    if base == 'openclaw':
        return ('openclaw', 'service' if args[:1] == ['gateway'] else 'cli')
    if base == 'cursor-agent':
        return ('cursor', 'cli')
    if base == 'cursor':
        return ('cursor', 'app')
    if base == 'devin':
        return ('devin', 'app' if '/devin.app/contents/macos/devin' in path else None)
    return None


def _scan():
    try:
        import psutil
    except Exception:
        return {}, False
    roles, complete = {}, True
    attrs = ['pid', 'exe', 'cmdline', 'status']
    uid = os.getuid() if hasattr(os, 'getuid') else None
    if uid is not None:
        attrs.append('uids')
    started = time.monotonic()
    try:
        # psutil 6+ no longer validates PID reuse in process_iter; exe() is
        # cached by Process objects. Do not refresh the time on an old identity.
        clear = getattr(psutil.process_iter, 'cache_clear', None)
        if not callable(clear):
            return {}, False
        clear()
        for index, proc in enumerate(psutil.process_iter(attrs=attrs, ad_value=None)):
            if index >= MAX_PROCESSES or time.monotonic() - started > MAX_SCAN_SECONDS:
                complete = False
                break
            try:
                # psutil 7.x exposes info; 8.x adds snapshot (info remains a shim).
                snapshot = getattr(proc, 'snapshot', None)
                info = snapshot.as_dict() if snapshot is not None else proc.info
                if uid is not None:
                    owner = info.get('uids')
                    if owner is None:
                        complete = False
                        continue
                    if owner.real != uid:
                        continue
                if info.get('status') in ('zombie', 'dead'):
                    continue
                exe, argv = info.get('exe'), info.get('cmdline')
                if not exe or not argv:
                    complete = False
                    continue
                match = identify(exe, argv)
                if match:
                    runtime, role = match
                    # Preserve multiple observed roles without counting agents.
                    observed_roles = roles.setdefault(runtime, set())
                    if role:
                        observed_roles.add(role)
            except psutil.NoSuchProcess:
                continue
            except (psutil.AccessDenied, psutil.ZombieProcess):
                complete = False
    except Exception:
        complete = False
    return roles, complete


def observed():
    """Return only aggregate state, roles and observation time for supported probes."""
    global _cache
    with _lock:
        now = time.monotonic()
        if _cache is not None and 0 <= now - _cache[0] < TTL:
            return copy.deepcopy(_cache[1])
        roles, complete = _scan()
        at = time.time()
        result = {runtime: {
            'state': 'present' if runtime in roles else ('not_observed' if complete else 'unknown'),
            'roles': sorted(roles.get(runtime, ())), 'observed_at': at,
        } for runtime in SUPPORTED}
        _cache = (time.monotonic(), result)
        return copy.deepcopy(result)


def for_runtime(runtime):
    """Unimplemented probes are unknown, never a confident false."""
    return observed().get(runtime, {'state': 'unknown', 'roles': [], 'observed_at': None})
