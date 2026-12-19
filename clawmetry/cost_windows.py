"""One definition of "today", "this week" and "this month" for every cost surface.

Before this module ClawMetry computed the same three windows four different
ways, and a customer comparing the hosted dashboard, localhost and the desk
device on 2026-08-22 got three different answers that were all "correct":

    surface                          today        week              month
    sync.py _build_daily_usage       local day    calendar (Mon)    calendar (1st)
    dashboard _get_cost_summary      UTC+1 day    rolling 7d        rolling 30d
    dashboard _get_budget_status     local day    calendar (Mon)    calendar (1st)
    routes/infra cost-optimization   UTC day      rolling 7d        rolling 30d

On a Saturday a rolling 7 days spans 8 calendar days while a calendar week
spans 6, so the same spend legitimately renders as two different weekly
totals. That is not a rounding difference the user can be expected to
absorb; it reads as the product being broken.

The convention here is CALENDAR windows in the node's LOCAL timezone:

  * today  - the local calendar day
  * week   - the local calendar week, starting Monday
  * month  - the local calendar month, from the 1st

Rationale: cost is a billing-shaped number, and "this month" means the month
you will be billed for, not a rolling 30 days. Local, because the daemon runs
on the user's machine and "today" is the user's today. The old
``CET = timezone(timedelta(hours=1))`` was a fixed offset with no DST, so it
was wrong for Europe half the year and wrong for everyone else all year.

The day BUCKETS those windows filter are aligned to the same clock, by
``local_day()`` below and its SQL twin. They were not, once: a day was
``substr(ts, 1, 10)`` over whatever timestamp string the runtime wrote, so a
runtime writing UTC put a user in California's 5pm spend on tomorrow. The
window said "today, local" and the buckets said "today, wherever that runtime
thinks it is" — the same disagreement this module was written to end, one
layer down.
"""
from datetime import date as _date, datetime, timedelta
import math
import re


def now_local():
    """Timezone-aware 'now' in the node's local timezone, DST included."""
    return datetime.now().astimezone()


def window_start_days(now=None):
    """(today, week, month) window starts as ``YYYY-MM-DD`` strings.

    Suitable for comparing against DuckDB's day-bucketed rollup rows, which
    are ``YYYY-MM-DD`` strings. Inclusive lower bounds: a row belongs to the
    window when ``row_day >= start``.
    """
    n = now or now_local()
    return (
        n.strftime("%Y-%m-%d"),
        (n - timedelta(days=n.weekday())).strftime("%Y-%m-%d"),
        n.strftime("%Y-%m-01"),
    )


def window_start_epochs(now=None):
    """(today, week, month) window starts as POSIX timestamps.

    Suitable for filtering entries that carry an epoch timestamp, such as the
    in-process OTLP cost ring.
    """
    # now_local() carries a fixed offset that may differ from midnight's.
    # Let timestamp() resolve each local date, keeping explicit zones intact.
    n = now if now is not None else now_local().replace(tzinfo=None, fold=0)
    midnight = n.replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        midnight.timestamp(),
        (midnight - timedelta(days=n.weekday())).timestamp(),
        midnight.replace(day=1).timestamp(),
    )


def days_elapsed_in_month(now=None):
    """Whole days of the current calendar month so far, at least 1.

    Used to project a monthly cost from month-to-date spend without dividing
    by a rolling-30 constant that does not match the window being summed.
    """
    n = now or now_local()
    return max(1, n.day)


# ── day buckets ──────────────────────────────────────────────────────────
#
# A window is only as honest as the buckets it filters. ``window_start_days``
# returns node-local calendar days, so a row's day key has to be a node-local
# calendar day too, or the comparison silently mixes two clocks.
#
# The rule, matching DuckDB's TIMESTAMPTZ semantics exactly so the Python and
# SQL paths cannot disagree:
#
#   carries an offset ("...Z", "...+02:00")  -> convert to node-local, take the date
#   naive ("2026-08-24 23:30:00")            -> already local, take the date
#   epoch seconds / milliseconds            -> convert to node-local date
#   eight-digit YYYYMMDD                    -> preserve the existing date form
#   unparseable                              -> fall back to the leading 10
#                                               characters if they are a date,
#                                               else no bucket
#
# The fallback matters: a bucket key we cannot derive must not become today,
# or unparsed rows would pile onto whatever day the code happened to run.


def _normalize_ts(text):
    """Make a timestamp string parseable by ``datetime.fromisoformat``.

    Handles the shapes ``fromisoformat`` rejects on the Python versions we
    support: a trailing ``Z``, sub-second precision finer than microseconds
    (some runtimes write nanoseconds), and 1/2/4/5-digit fractional seconds
    rejected on Python 3.9/3.10. Treating those as unparseable would push real
    rows onto the string-prefix fallback, which is the behaviour this is
    replacing.
    """
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    # Trim fractional seconds to 6 digits and pad 1/2/4/5-digit fractions to 6
    # for Python 3.9/3.10 compatibility: 2026-08-24T23:30:00.123456789+00:00
    dot = s.find(".")
    if dot != -1:
        end = dot + 1
        while end < len(s) and s[end].isdigit():
            end += 1
        frac_len = end - (dot + 1)
        if frac_len > 6:
            s = s[: dot + 7] + s[end:]
        elif frac_len in (1, 2, 4, 5):
            s = s[:end] + ("0" * (6 - frac_len)) + s[end:]
    return s


_MIN_EPOCH = -62135596800.0   # 0001-01-01T00:00:00Z
_MAX_EPOCH = 253402300800.0   # 10000-01-01T00:00:00Z (exclusive)
_OUT_OF_RANGE = object()


def _parse_local_datetime(ts):
    """Parse ``ts`` into a node-local ``datetime`` matching
    :func:`timestamp_expr_sql`.

    Returns a ``datetime``, ``_OUT_OF_RANGE`` when the value is a valid
    timestamp/number outside years 1..9999 (so callers do not apply a string
    prefix fallback), or ``None`` when unparseable.
    """
    if ts is None or isinstance(ts, bool):
        return _OUT_OF_RANGE
    s = str(ts).strip()
    if not s:
        return _OUT_OF_RANGE
    # Date-only basic ISO is ambiguous with early Unix seconds. Preserve this
    # existing source shape before interpreting numeric timestamp strings.
    if re.fullmatch(r"[0-9]{8}", s):
        try:
            d = _date(int(s[:4]), int(s[4:6]), int(s[6:]))
            return datetime(d.year, d.month, d.day)
        except ValueError:
            pass
    try:
        epoch = float(s)
    except ValueError:
        pass
    else:
        if not math.isfinite(epoch):
            return _OUT_OF_RANGE
        if abs(epoch) > 1e11:
            epoch /= 1000
        if epoch < _MIN_EPOCH or epoch >= _MAX_EPOCH:
            return _OUT_OF_RANGE
        try:
            return datetime.fromtimestamp(epoch)
        except (ValueError, OverflowError, OSError):
            return _OUT_OF_RANGE
    try:
        dt = datetime.fromisoformat(_normalize_ts(s))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        return dt
    try:
        return dt.astimezone()
    except (ValueError, OverflowError, OSError):
        return _OUT_OF_RANGE


def local_day(ts):
    """Node-local calendar day (``YYYY-MM-DD``) for a source timestamp, or
    ``None`` when no day can be derived.

    The Python half of the day bucket. ``day_expr_sql`` is the SQL half; they
    must agree, and ``tests/test_day_bucket_local.py`` asserts they do on the
    same inputs.
    """
    dt = _parse_local_datetime(ts)
    if dt is _OUT_OF_RANGE:
        return None
    if dt is not None:
        return dt.date().isoformat()
    s = str(ts).strip()
    prefix = s[:10]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", prefix):
        return None
    try:
        _date.fromisoformat(prefix)
    except ValueError:
        return None
    return prefix


def day_expr_sql(col: str = "ts") -> str:
    """SQL for the same bucket, for DuckDB.

    ``TRY_CAST`` so one malformed row cannot fail the whole aggregate, and a
    ``COALESCE`` onto the old string prefix so a row DuckDB will not parse
    still lands in the bucket it used to. Cast through ``DATE`` to ``VARCHAR``
    rather than returning a TIMESTAMPTZ: handing one back to Python requires a
    timezone library that is not a dependency here.

    The one place this and :func:`local_day` deliberately differ is a
    timestamp with NO derivable day. Here it keeps its old junk bucket; there
    it returns ``None`` and the row is skipped, because the rollup tables key
    on a real ``DATE`` column and cannot store a junk value. That split
    predates this change and is unchanged by it.
    """
    return (
        f"COALESCE(CAST(CAST({timestamp_expr_sql(col)} AS DATE) AS VARCHAR),"
        f" substr(CAST({col} AS VARCHAR), 1, 10))"
    )


def timestamp_expr_sql(col: str = "ts") -> str:
    """Safe source timestamp as TIMESTAMPTZ, or NULL when unparseable.

    Keep the same basic-date precedence and seconds/milliseconds convention
    as local_day. Callers supply a trusted SQL expression, never source text.
    """
    text = f"trim(CAST({col} AS VARCHAR))"
    number = f"TRY_CAST({text} AS DOUBLE)"
    seconds = f"(CASE WHEN abs({number}) > 1e11 THEN {number}/1000 ELSE {number} END)"
    # Bound the actual argument to to_timestamp, not just the final DATE cast:
    # nonfinite or enormous source values must not abort the aggregate.
    epoch = (f"CASE WHEN isfinite({number}) AND {seconds} >= -62135596800 "
             f"AND {seconds} < 253402300800 THEN {seconds} ELSE NULL END")
    basic = f"TRY_STRPTIME(CASE WHEN regexp_full_match({text}, '[0-9]{{8}}') THEN {text} END, '%Y%m%d')"
    candidate = (
        f"COALESCE(CAST({basic} AS TIMESTAMPTZ),"
        f" to_timestamp({epoch}), TRY_CAST({col} AS TIMESTAMPTZ))"
    )
    # DuckDB accepts literal +/-infinity and years outside datetime's range.
    # Require both the UTC instant and the node-local proleptic AD date to stay
    # inside years 1..9999 so e.g. '10000-01-01T00:00:00Z' in negative-offset
    # zones and '0001-01-01T00:00:00Z' (BC in local time) cannot diverge from
    # Python's datetime bounds.
    return (
        f"CASE WHEN isfinite({candidate}) "
        f"AND {candidate} >= TIMESTAMPTZ '0001-01-01 00:00:00+00' "
        f"AND {candidate} < TIMESTAMPTZ '10000-01-01 00:00:00+00' "
        f"AND CAST({candidate} AS DATE) BETWEEN DATE '0001-01-01' AND DATE '9999-12-31' "
        f"THEN {candidate} ELSE NULL END"
    )


def local_hour(ts):
    """Node-local hour of day (0-23) for a source timestamp, or ``None``.

    The hour twin of :func:`local_day`, for the activity heatmap's
    (day x hour) buckets. Uses the same clock and epoch rules as
    :func:`local_day`: 8-digit dates, epoch seconds/milliseconds, and
    offset-carrying ISO strings convert to node-local time; naive strings are
    already local.
    """
    dt = _parse_local_datetime(ts)
    if dt is _OUT_OF_RANGE:
        return None
    if dt is not None:
        return dt.hour
    s = str(ts).strip()
    # Fall back to the literal hour field only for ISO-ish date+hour prefixes
    # (never arbitrary text or numeric epoch-millisecond strings).
    if len(s) < 13 or s[10] not in ("T", "t", " "):
        return None
    if len(s) > 13 and s[13].isdigit():
        return None
    prefix = s[:10]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", prefix):
        return None
    try:
        _date.fromisoformat(prefix)
    except ValueError:
        return None
    hh = s[11:13]
    return int(hh) if hh.isdigit() and 0 <= int(hh) <= 23 else None


def hour_expr_sql(col: str = "ts") -> str:
    """SQL for the same hour bucket, for DuckDB.

    Mirrors :func:`day_expr_sql` and :func:`local_hour`: parses basic dates,
    epoch seconds/milliseconds, and ISO timestamps via
    :func:`timestamp_expr_sql`, falling back to the literal hour field only
    for unparseable ISO-ish strings whose date prefix is valid and whose hour
    is in ``0..23``.
    """
    text = f"trim(CAST({col} AS VARCHAR))"
    fallback_date = (
        f"TRY_STRPTIME("
        f"CASE WHEN TRY_CAST({col} AS TIMESTAMPTZ) IS NULL "
        f"AND regexp_full_match(substr({text}, 1, 13), "
        f"'[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[Tt ][0-9]{{2}}') "
        f"AND (length({text}) = 13 OR NOT regexp_full_match(substr({text}, 14, 1), '[0-9]')) "
        f"THEN substr({text}, 1, 10) END, '%Y-%m-%d')"
    )
    fallback_hr = f"TRY_CAST(substr({text}, 12, 2) AS INTEGER)"
    fallback = (
        f"CASE WHEN {fallback_date} IS NOT NULL "
        f"AND {fallback_hr} BETWEEN 0 AND 23 "
        f"THEN {fallback_hr} ELSE NULL END"
    )
    return (
        f"COALESCE("
        f"CAST(EXTRACT(hour FROM {timestamp_expr_sql(col)}) AS INTEGER), "
        f"{fallback})"
    )
