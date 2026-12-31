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
    parser.add_argument("--waste", action="store_true",
                        help="Roll up what loops, retries and no-progress "
                             "sessions cost, from the local store")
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


def _run_waste(args):
    """The fleet loop-cost roll-up (REQ-EVD-WASTE-001).

    Reads the local store (the daemon's recorded sessions), not the
    transcript scan: the detectors need recorded events, and the
    store is where they live. Every figure prints with the basis the
    roll-up stamped on it.
    """
    from clawmetry import fleet_waste

    since, until = _window(args)
    store, _source = c.get_read_store()
    bundles = fleet_waste.sessions_from_store(store, call=c.call)
    report = fleet_waste.rollup(bundles, since=since, until=until)
    if args.as_json:
        c.emit_json(report)
        return c.EXIT_OK

    print("ClawMetry loop and retry cost — recorded sessions on this node")
    if not report["sessions"]:
        print("No recorded sessions found in this window.")
        print()
        print(CLOSING)
        return c.EXIT_OK
    money = report["waste_usd"]
    money_text = c.fmt_cost(money) if money is not None else "unknown"
    basis = report["provenance"]["waste_usd"]["basis"]
    print(f"{report['sessions_flagged']} of {report['sessions']} sessions "
          f"looped, retried or stalled; {report['wasted_calls']} wasted "
          f"tool calls; waste cost {money_text} ({basis}).")
    if report["sessions_unpriced"]:
        print(f"{report['sessions_unpriced']} session(s) have no recorded "
              "cost and are counted in calls only.")
    for label, key in (("Runtime", "by_runtime"), ("Node", "by_node")):
        buckets = report[key]
        if not buckets:
            continue
        print()
        c.print_table([
            dict(name=name, sessions=b["sessions"], flagged=b["sessions_flagged"],
                 wasted=f"{b['wasted_calls']:,}",
                 cost=(c.fmt_cost(b["waste_usd"])
                       if b["waste_usd"] is not None else "unknown"))
            for name, b in buckets.items()
        ], [("name", label, 44), ("sessions", "Sessions", 16),
            ("flagged", "Flagged", 16), ("wasted", "Wasted calls", 26),
            ("cost", "Waste cost", 26)])
    print()
    print(CLOSING)
    return c.EXIT_OK


def run(args):
    if getattr(args, "waste", False):
        return _run_waste(args)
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
