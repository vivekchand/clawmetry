"""Calendar-period usage for hosted runtime filters, from one rollup read."""
import math


def _safe_tokens(value):
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    try:
        num = float(value) if isinstance(value, str) else value
        if isinstance(num, float) and not math.isfinite(num):
            return 0
        return int(num)
    except (TypeError, ValueError, OverflowError):
        return 0


def _safe_cost(value):
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return num if math.isfinite(num) else 0.0


def runtime_periods(rows, today, week_start, month_start):
    """Use the same local-day boundaries and billing scope as /api/usage."""
    import dashboard

    result = {}
    for row in (rows or ()):
        if not isinstance(row, dict):
            continue
        day = str(row.get('day') or '')[:10]
        runtime = str(row.get('runtime') or 'openclaw')
        if not day or day > today:
            continue
        bucket = result.setdefault(runtime, {
            'today': 0, 'week': 0, 'month': 0,
            'todayCost': 0.0, 'weekCost': 0.0, 'monthCost': 0.0,
        })
        tokens = _safe_tokens(row.get('tokens'))
        cost = _safe_cost(row.get('cost_usd'))
        for period, start in (('today', today), ('week', week_start), ('month', month_start)):
            if day >= start:
                bucket[period] += tokens
                bucket[period + 'Cost'] += cost
    for runtime, bucket in result.items():
        for period in ('today', 'week', 'month'):
            bucket[period + 'Cost'] = round(bucket[period + 'Cost'], 6)
        bucket['billingCoverage'] = dashboard._get_billing_coverage(
            [], bucket['todayCost'], bucket['weekCost'], bucket['monthCost'],
            runtime=runtime, fallback_all_covered_when_no_models=True)
    return result
