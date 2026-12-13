"""One read-side schedule authority check for HTTP and daemon actions."""

CATALOGUE_UNAVAILABLE = "The native schedule list is unavailable. No schedule was changed. Try again when the native gateway is ready."
ACTION_REFUSED = "The schedule owner is unavailable, unsupported or ambiguous. No schedule was changed."


class ScheduleActionRefused(ValueError):
    """A fixed refusal; never carries native output or caller content."""


def _native_id(value):
    try:
        return (isinstance(value, str) and bool(value) and value == value.strip()
                and not value.startswith("-") and len(value) <= 4096
                and "[REDACTED:" not in value and "[WITHHELD:" not in value
                and len(value.encode("utf-8")) <= 4096
                and not any(ord(char) < 32 or ord(char) == 127 for char in value))
    except UnicodeError:
        return False


def native_cron_jobs(listed):
    """Return a complete validated catalogue, or None, never a guessed empty."""
    if (not isinstance(listed, dict) or listed.get("ok") is not True
            or listed.get("result_content_withheld", False) is not False):
        return None
    result = listed.get("result")
    if isinstance(result, list):
        jobs = result
    elif isinstance(result, dict):
        if "jobs" in result and "crons" in result and result["jobs"] != result["crons"]:
            return None
        jobs = result.get("jobs") if "jobs" in result else result.get("crons")
    else:
        return None
    if not isinstance(jobs, list) or len(jobs) > 10000:
        return None
    output, seen = [], set()
    for job in jobs:
        if not isinstance(job, dict):
            return None
        identity = job.get("id", job.get("cron_id"))
        if (not _native_id(identity) or identity in seen
                or "id" in job and "cron_id" in job and job["id"] != job["cron_id"]
                or "enabled" in job and not isinstance(job["enabled"], bool)):
            return None
        seen.add(identity)
        output.append({**job, "id": identity})
    return output


def check_schedule_owner(job_id, runtime, lookup, native_list):
    """None permits dispatch; a fixed (message,status) tuple refuses it."""
    if not isinstance(runtime, str):
        return "The schedule runtime must be a name.", 400
    runtime = runtime.strip().lower()
    if runtime and runtime != "openclaw":
        return "This endpoint cannot manage schedules for this runtime. No schedule was changed.", 501
    if job_id is None:  # Existing OpenClaw creation/bulk scope.
        return None
    if not _native_id(job_id):
        return "The schedule identifier is unavailable or invalid.", 400
    query = {"cron_id": job_id, "limit": 2}
    if runtime:
        query["agent_type"] = runtime
    try:
        rows = lookup(**query)
    except Exception:  # noqa: BLE001 - unavailable source is not proof of ownership
        rows = None
    if not isinstance(rows, list) or any(not isinstance(row, dict) or
            row.get("cron_id") != job_id or not isinstance(row.get("agent_type"), str)
            or not row["agent_type"] for row in rows):
        rows = None
    if rows is None and not runtime:
        return "The schedule owner is unavailable. Select the runtime or retry when the local store is ready.", 503
    owners = {row["agent_type"] for row in (rows or [])}
    if not runtime and len(owners) > 1:
        return "This identifier belongs to more than one runtime. Select the schedule runtime.", 409
    if owners and "openclaw" not in owners:
        return "This schedule belongs to another runtime. No schedule was changed.", 409
    if owners:
        return None
    try:
        jobs = native_cron_jobs(native_list())
    except Exception:  # noqa: BLE001 - native unavailability cannot establish absence
        jobs = None
    if jobs is None:
        return CATALOGUE_UNAVAILABLE, 503
    if not any(job["id"] == job_id for job in jobs):
        return "The native scheduler does not have this schedule.", 404
    return None
