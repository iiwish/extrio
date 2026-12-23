"""Read-time schedule projections. Never persist a computed overdue flag."""
from datetime import UTC, datetime, timedelta

OVERDUE_GRACE = timedelta(minutes=10)


def overdue_before(now):
    return (now - OVERDUE_GRACE).astimezone(UTC).replace(tzinfo=None).isoformat()


def with_schedule_summary(source, now=None):
    schedule = source.get("schedule")
    if not schedule:
        return source
    summary = {key: schedule.get(key) for key in (
        "revision", "enabled", "cronExpression", "timezone", "nextRunAt", "pauseReason", "lastSkippedAt", "lastSkipReason",
    )}
    summary["overdue"] = bool(schedule["enabled"] and schedule.get("nextRunAt")
                              and datetime.fromisoformat(schedule["nextRunAt"]) < (now or datetime.now(UTC)) - OVERDUE_GRACE)
    return {**source, "scheduleSummary": summary}
