"""Read-only evidence that a Cursor CLI process owns one native session.

A cwd, saved chat, argv resume flag or transcript timestamp cannot establish
current ownership. Capability remains unknown for SDK/platform versions whose
live descriptor lifecycle has not been independently qualified.
"""

from __future__ import annotations

import math
import os
import re
import struct
import sys

# Entries require an actual owned native run, including chat switching and
# history selectors, followed by independent review. Fixtures cannot add one.
QUALIFIED_PROTOCOLS = frozenset()
_VERSION = re.compile(r"/cursor-agent/versions/([A-Za-z0-9._-]{1,128})/")
_VALUE_OPTIONS = frozenset(
    {
        "--api-key",
        "--header",
        "-H",
        "--endpoint",
        "-e",
        "--output-format",
        "--mode",
        "--model",
        "--sandbox",
        "--workspace",
        "--add-dir",
        "--plugin-dir",
        "--worktree-base",
    }
)
_OPTIONAL_OPTIONS = frozenset({"--resume", "--worktree", "-w"})
_SWITCH_OPTIONS = frozenset(
    {
        "--print",
        "-p",
        "--stream-partial-output",
        "--plan",
        "--continue",
        "--force",
        "-f",
        "--yolo",
        "--auto-review",
        "--approve-mcps",
        "--trust",
        "--skip-worktree-setup",
    }
)
_NON_AGENT_COMMANDS = frozenset(
    {
        "ls",
        "resume",
        "persist",
        "create-chat",
        "login",
        "logout",
        "status",
        "whoami",
        "models",
        "about",
        "update",
        "mcp",
        "plugin",
        "worker",
        "bedrock",
        "generate-rule",
        "rule",
        "help",
        "install-shell-integration",
        "uninstall-shell-integration",
    }
)


def _darwin_exact_argv(pid):
    """KERN_PROCARGS2 argv only; do not retain or print its environment tail."""
    import ctypes
    import ctypes.util

    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, int(pid))  # CTL_KERN/KERN_PROCARGS2, Darwin SDK.
    size = ctypes.c_size_t()
    call = libc.sysctl
    call.argtypes = [
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p,
        ctypes.c_size_t,
    ]
    call.restype = ctypes.c_int
    if (
        call(mib, 3, None, ctypes.byref(size), None, 0) != 0
        or not 4 < size.value <= 1048576
    ):
        return []
    buffer = ctypes.create_string_buffer(size.value)
    if call(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        return []
    raw = buffer.raw[: size.value]
    return _decode_darwin_argv(raw)


def _decode_darwin_argv(raw):
    if len(raw) < 4:
        return []
    argc = struct.unpack_from("=i", raw)[0]
    if not 0 < argc <= 4096:
        return []
    at = raw.find(b"\0", 4)
    if at < 0:
        return []
    while at < len(raw) and raw[at] == 0:
        at += 1
    argv = []
    for _ in range(argc):
        end = raw.find(b"\0", at)
        if end < 0:
            return []
        argv.append(raw[at:end].decode("utf-8", "replace"))
        at = end + 1
    return argv


def exact_argv(pid):
    from clawmetry import process_control as pc

    try:
        if pc._psutil is not None:
            return list(pc._psutil.Process(int(pid)).cmdline())
        if pc._IS_LINUX:
            return pc._proc_cmdline(pid)  # Native NUL-separated /proc vector.
        if pc._IS_MACOS:
            return _darwin_exact_argv(pid)
    except (OSError, ValueError, TypeError):
        return []
    except Exception:
        return []
    return []  # A whitespace-split command string is not identity evidence.


def _entry(argv):
    if not argv:
        return None
    path = str(argv[0]).replace("\\", "/")
    base = path.rsplit("/", 1)[-1].lower()
    version = _VERSION.search(path)
    if base in ("cursor-agent", "cursor-agent.exe"):
        return 1, version.group(1) if version else None
    if base not in ("node", "node.exe") or not version:
        return None
    at = 1
    while at < len(argv) and str(argv[at]) in (
        "--use-env-proxy",
        "--enable-source-maps",
    ):
        at += 1
    if at >= len(argv):
        return None
    script = str(argv[at]).replace("\\", "/")
    if (
        script.rsplit("/", 1)[-1] != "index.js"
        or script.rsplit("/", 1)[0] != path.rsplit("/", 1)[0]
    ):
        return None
    return at + 1, version.group(1)


def agent_execution(argv):
    """Refuse selectors/workers and unknown CLI syntax, before reading stores."""
    entry = _entry(argv)
    if entry is None:
        return False
    at, _ = entry
    while at < len(argv):
        arg = str(argv[at])
        if arg == "--":
            return at + 1 >= len(argv) or str(argv[at + 1]) not in _NON_AGENT_COMMANDS
        if arg in ("--help", "-h", "--version", "-v", "--list-models"):
            return False
        key = arg.split("=", 1)[0]
        if key in _VALUE_OPTIONS:
            if "=" not in arg:
                if at + 1 >= len(argv):
                    return False
                at += 1
        elif key in _OPTIONAL_OPTIONS:
            if (
                "=" not in arg
                and at + 1 < len(argv)
                and not str(argv[at + 1]).startswith("-")
            ):
                at += 1
        elif arg in _SWITCH_OPTIONS or (
            arg.startswith("-")
            and not arg.startswith("--")
            and set(arg[1:]) <= {"p", "f"}
        ):
            pass
        elif arg.startswith("-"):
            return False
        else:
            if arg in _NON_AGENT_COMMANDS:
                return False
            return True  # `agent` command or a positional prompt.
        at += 1
    return True


def owned_process(pid):
    """Never infer authority from a readable foreign process or root access."""
    from clawmetry import process_control as pc

    try:
        if pc._psutil is not None:
            process = pc._psutil.Process(int(pid))
            if pc._IS_WINDOWS:
                own = pc._psutil.Process(os.getpid()).username()
                return bool(own) and process.username().casefold() == own.casefold()
            ids = process.uids()
            return ids.real == os.getuid() and ids.effective == os.geteuid()
        if pc._IS_LINUX:
            return os.stat("/proc/" + str(int(pid))).st_uid == os.geteuid()
        if pc._IS_MACOS:
            info = _darwin_proc_info(pid)
            return bool(
                info and info["uid"] == os.geteuid() and info["ruid"] == os.getuid()
            )
    except Exception:
        return False
    return False


def _darwin_proc_info(pid):
    """Fixed PROC_PIDTBSDINFO ABI: PID, owner and microsecond birth time."""
    import ctypes

    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    call = library.proc_pidinfo
    call.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    call.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(136)
    if call(int(pid), 3, 0, buffer, len(buffer)) != len(buffer):
        return None
    raw = buffer.raw
    if struct.unpack_from("=I", raw, 12)[0] != int(pid):
        return None
    seconds, microseconds = struct.unpack_from("=QQ", raw, 120)
    return {
        "uid": struct.unpack_from("=I", raw, 20)[0],
        "ruid": struct.unpack_from("=I", raw, 28)[0],
        "birth": f"darwin:{seconds}:{microseconds}",
    }


def actual_executable(pid):
    """Use the OS executable path, never a caller-controlled argv[0]."""
    from clawmetry import process_control as pc

    try:
        if pc._psutil is not None:
            path = pc._psutil.Process(int(pid)).exe()
        elif pc._IS_LINUX:
            path = os.readlink("/proc/" + str(int(pid)) + "/exe")
        elif pc._IS_MACOS:
            import ctypes

            library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
            call = library.proc_pidpath
            call.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            call.restype = ctypes.c_int
            buffer = ctypes.create_string_buffer(4096)
            if call(int(pid), buffer, len(buffer)) <= 0:
                return None
            path = os.fsdecode(buffer.value)
        else:
            return None
        return os.path.realpath(path) if path else None
    except Exception:
        return None


def process_birth_token(pid):
    """Preserve native start precision instead of rounding to one second."""
    from clawmetry import process_control as pc

    try:
        if pc._psutil is not None or pc._IS_WINDOWS:
            epoch = pc._proc_start_epoch(pid)
            return (
                "epoch-exact:" + repr(epoch)
                if epoch is not None and math.isfinite(epoch) and epoch > 0
                else None
            )
        if pc._IS_LINUX:
            with open("/proc/" + str(int(pid)) + "/stat") as stream:
                value = stream.read(65536)
            fields = value[value.rfind(")") + 2 :].split()
            return (
                "linux-ticks:" + fields[19]
                if len(fields) > 19 and fields[19].isdigit()
                else None
            )
        if pc._IS_MACOS:
            info = _darwin_proc_info(pid)
            return info["birth"] if info else None
    except Exception:
        return None
    return None


def qualified_process(pid):
    if not owned_process(pid):
        return False
    argv = exact_argv(pid)
    executable = actual_executable(pid)
    if (
        not executable
        or not argv
        or not os.path.isabs(argv[0])
        or os.path.normcase(os.path.realpath(argv[0])) != os.path.normcase(executable)
    ):
        return False
    entry = _entry([executable] + argv[1:])
    return bool(
        entry
        and entry[1] is not None
        and agent_execution([executable] + argv[1:])
        and (sys.platform, entry[1]) in QUALIFIED_PROTOCOLS
    )


def candidate_pids():
    """Return runtime candidates, not an authorization; None means unreadable."""
    from clawmetry import process_control as pc

    if not any(platform == sys.platform for platform, _version in QUALIFIED_PROTOCOLS):
        return None  # Do not inspect user processes for an unqualified protocol.
    if pc._psutil is not None:
        try:
            matches = []
            for process in pc._psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    info = process.info
                    argv = info.get("cmdline") or []
                    if any("cursor-agent" in str(value).lower() for value in argv):
                        matches.append(int(info["pid"]))
                except Exception:
                    continue
            return matches
        except Exception:
            return None
    # One ps inventory, not one process command per machine process. Exact
    # argv is read separately only for matching native runtime candidates.
    out = (
        pc._run(["ps", "-axo", "pid=,command="], timeout=8)
        if not pc._IS_WINDOWS
        else None
    )
    if out is None:
        return None
    matches = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if (
            len(parts) == 2
            and parts[0].isdigit()
            and "cursor-agent" in parts[1].lower()
        ):
            matches.append(int(parts[0]))
    return matches


def live_session_ids(pid):
    """Only native store descriptors; directories and caller cwd do not bind."""
    from clawmetry import process_control as pc

    root = os.path.realpath(
        os.path.expanduser(
            os.environ.get("CLAWMETRY_CURSOR_CHATS_ROOT")
            or os.path.join("~", ".cursor", "chats")
        )
    ).replace("\\", "/")
    try:
        if pc._psutil is not None:
            paths = [item.path for item in pc._psutil.Process(int(pid)).open_files()]
        elif pc._IS_LINUX:
            paths = []
            with os.scandir("/proc/" + str(int(pid)) + "/fd") as entries:
                for entry in entries:
                    try:
                        paths.append(os.readlink(entry.path))
                    except OSError:
                        continue
        elif pc._IS_MACOS:
            out = pc._run(["lsof", "-a", "-p", str(int(pid)), "-Fn"], timeout=8)
            if out is None:
                return None
            paths = [line[1:] for line in out.splitlines() if line.startswith("n")]
        else:
            return None
    except Exception:
        return None
    result = set()
    prefix = root.rstrip("/") + "/"
    for path in paths:
        normalized = str(path).replace("\\", "/")
        if not normalized.startswith(prefix):
            continue
        parts = normalized[len(prefix) :].split("/")
        if len(parts) == 3 and parts[2] in ("store.db", "store.db-wal", "store.db-shm"):
            result.add(parts[1])
    return result
