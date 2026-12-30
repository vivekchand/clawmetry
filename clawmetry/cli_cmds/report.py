"""Show local Claude Code and Codex usage without a store."""
from __future__ import annotations

from datetime import datetime, timezone

from clawmetry import instant_report
from clawmetry.cli_cmds import _common as c

CLOSING = "This is one machine. ClawMetry keeps the whole history, every machine, every runtime."


def register(sub):
    parser = sub.add_parser("report", help="Estimate activity and cost from local logs")
    c.add_window_flags(parser, default_since="30d")
    parser.add_argument("--all", action="store_true", help="Include all local history")
    c.add_output_flags(parser)
    parser.set_defaults(_handler=run)


def _window(args):
    if args.all:
        return None, None
    try:
        start, end = c.resolve_window(args)
        since, until = map(instant_report.parse_time, (start, end))
        if (start and not since) or (end and not until) or (since and until and since > until):
            raise ValueError
        return since, until
    except (ValueError, OverflowError):
        raise c.CliError("bad_request", "Use a valid time window.", c.EXIT_USAGE)


def _table(label, rows, sessions=False):
    columns = [("name", label, 44)]
    if sessions:
        columns.append(("sessions", "Sessions", 16))
    columns.extend([("tokens", "Tokens", 26), ("cost", "Est. cost", 26)])
    print()
    c.print_table([
        dict(name=name, sessions=row.get("sessions"), tokens=f"{row['total_tokens']:,}",
             cost=c.fmt_cost(row["estimated_cost_usd"]))
        for name, row in rows
    ], columns)


def run(args):
    since, until = _window(args)
    report = instant_report.build_report(since, until)
    if args.as_json:
        c.emit_json(report)
        return c.EXIT_OK

    print("ClawMetry instant report — this machine")
    window = "All history" if args.all else f"Since {args.last or args.since}"
    if until:
        window += f" through {args.until}"
    print(f"{window} (UTC). Costs are estimated from local logs.")
    total = report["totals"]
    if not total["sessions"]:
        print("No local usage logs found in this window.")
    else:
        print()
        row = {k: f"{v:,}" for k, v in total.items()}
        row["cost"] = c.fmt_cost(total["estimated_cost_usd"])
        c.print_table([row], [
            ("sessions", "Sessions", 16), ("turns", "Turns", 16),
            ("input_tokens", "Input", 26), ("output_tokens", "Output", 26),
            ("cache_read_tokens", "Cache-read", 26), ("cache_write_tokens", "Cache-write", 26),
            ("cost", "Est. cost", 26),
        ])
        names = {"claude_code": "Claude Code", "codex": "Codex"}
        _table("Runtime", [(names[k], v) for k, v in report["by_runtime"].items()], sessions=True)
        models = sorted(report["by_model"].items(), key=lambda item: -item[1]["total_tokens"])
        if models:
            _table("Model", models[:10])
        end = (until or datetime.now(timezone.utc)).date()
        days = [(day, row) for day, row in sorted(report["by_day"].items())
                if 0 <= (end - datetime.fromisoformat(day).date()).days < 7]
        if days:
            _table("Day (UTC)", days)
        else:
            print("\nNo dated usage in the last seven days of this window.")
        print()
    print(CLOSING)
    return c.EXIT_OK
