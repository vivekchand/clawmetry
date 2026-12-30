"""Copy local session history or show archive coverage."""
from datetime import datetime, timezone

from clawmetry import history_archive
from clawmetry.cli_cmds import _common


def register(sub):
    parser = sub.add_parser("archive-history", help="Copy local session history")
    parser.add_argument("--status", action="store_true", help="Show archive coverage without copying files")
    _common.add_output_flags(parser)
    parser.set_defaults(_handler=run)


def _date(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def run(args):
    result = history_archive.archive_status() if args.status else history_archive.archive_history()
    if args.as_json:
        _common.emit_json(result)
    elif args.status:
        for runtime, row in result.items():
            span = ""
            if row["files"]:
                span = f" from {_date(row['oldest_mtime'])} to {_date(row['newest_mtime'])}"
            print(f"{runtime}  {row['files']} files, {row['bytes']} bytes{span}")
    else:
        for name, count in result.items():
            if name != "skip_reasons":
                print(f"{name.replace('_', ' ').capitalize()}  {count}")
        for reason, count in result["skip_reasons"].items():
            print(f"  {reason}  {count}")
