"""Agent-facing read CLI — `clawmetry sessions|activity|waste|progress|usage|selfevolve|report`.

Phase 1 of the Agent CLI (docs/CLI.md): the observability
surface the UI serves, readable from a terminal by humans, CI, and AI agents
closing a self-improve loop ("read my own telemetry, find waste, fix it").

Dispatched from ``clawmetry.cli.main`` on a fast path BEFORE the dashboard
import (~300 ms) so `clawmetry sessions --json` answers in tens of ms and the
process never tags itself CLAWMETRY_ROLE=dashboard — which lets
``local_store.get_store(read_only=True)`` pick the right transport on its own:
daemon HTTP proxy when the sync daemon owns the writer lock, direct read-only
DuckDB in single-process installs.

Grammar (one rule, no exceptions): ``clawmetry NOUN [ID] [read-facet flags]``.
Archive-history writes local preservation copies. Session manifests can
also write a new pin outside the evidence directory.
"""
from __future__ import annotations

# Nouns owned by this package. Checked against sys.argv[1] in cli.main's fast
# path; must never collide with the legacy _subcmds tuple in cli.py.
AGENT_COMMANDS = (
    "sessions",
    "activity",
    "waste",
    "progress",
    "usage",
    "selfevolve",
    "report",
    "session-manifest",
    "archive-history",
)


def dispatch(argv: list[str]) -> int:
    """Parse + run one agent-CLI command. Returns the process exit code."""
    from clawmetry.cli_cmds import _common

    try:
        if len(argv) > 1 and argv[0] == 'sessions' and argv[1] in ('list', 'inspect', 'watch'):
            from clawmetry import extensions
            extensions.load_plugins()
            result = extensions.call('cli.sessions', {'argv': argv[1:]})
            if result is None:
                raise _common.CliError('upgrade_required',
                    'Install the paid ClawMetry extension to use session investigations.',
                    _common.EXIT_ENTITLEMENT)
            return int(result)
        if argv and argv[0] in ("report", "session-manifest", "archive-history"):
            import argparse
            if argv[0] == "report":
                from clawmetry.cli_cmds import report as command
            elif argv[0] == "session-manifest":
                from clawmetry.cli_cmds import session_manifest as command
            else:
                from clawmetry.cli_cmds import archive_history as command

            parser = argparse.ArgumentParser(prog="clawmetry")
            command.register(parser.add_subparsers(dest="cmd"))
        else:
            parser = _common.build_parser()
        args = parser.parse_args(argv)
        handler = getattr(args, "_handler", None)
        if handler is None:  # pragma: no cover - argparse enforces a command
            parser.print_help()
            return _common.EXIT_USAGE
        return int(handler(args) or 0)
    except _common.CliError as err:
        return _common.fail(err)
    except KeyboardInterrupt:
        return _common.EXIT_OK
    except BrokenPipeError:
        # `clawmetry activity | head` — downstream closed the pipe; not an error.
        return _common.EXIT_OK
    except SystemExit as exc:  # argparse --help / usage errors
        code = exc.code
        if code is None:
            return _common.EXIT_OK
        return _common.EXIT_USAGE if code == 2 else int(code)
    except Exception as exc:  # never crash on bad input (repo rule)
        return _common.fail(
            _common.CliError("internal", f"unexpected error: {exc}", _common.EXIT_ERROR)
        )
