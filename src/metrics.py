from collections.abc import Iterable
from datetime import datetime
from sqlite3 import Row

SUCCESSFUL_RESULTS = ("Normal", "Slow")


def uptime(successes: int, evaluated: int) -> float | None:
    return successes / evaluated * 100 if evaluated else None


def classify_check(
    http_status: int | None,
    elapsed_ms: float,
    slow_threshold_ms: float,
    error_type: str | None = None,
) -> tuple[str, str | None]:
    if error_type is not None:
        return "Unavailable", error_type
    if http_status is None or not 200 <= http_status < 300:
        return "Unavailable", "http_error"
    if elapsed_ms > slow_threshold_ms:
        return "Slow", None
    return "Normal", None


def estimate_incident_duration(started_at: str, recovered_at: str) -> float | None:
    elapsed = datetime.fromisoformat(recovered_at) - datetime.fromisoformat(started_at)
    seconds = elapsed.total_seconds()
    return seconds * 1000 if seconds >= 0 else None


def summarize_measurements(
    checks: Iterable[Row], incidents: Iterable[Row], observation_gap_pending: bool
) -> dict:
    status = "Pending"
    successes = failures = skipped = gaps = 0
    total_latency = 0.0
    minimum_latency = maximum_latency = None

    for check in checks:
        if check["result"] == "Skipped":
            skipped += 1
            continue
        status = check["result"]
        gaps += check["observation_gap"]
        if status not in SUCCESSFUL_RESULTS:
            failures += 1
            continue
        successes += 1
        latency = check["elapsed_ms"]
        total_latency += latency
        minimum_latency = latency if minimum_latency is None else min(minimum_latency, latency)
        maximum_latency = latency if maximum_latency is None else max(maximum_latency, latency)

    incident_count = 0
    total_duration = None
    for incident in incidents:
        incident_count += 1
        duration = incident["estimated_duration_ms"]
        if duration is not None:
            total_duration = (total_duration or 0.0) + duration

    evaluated = successes + failures
    return {
        "status": status,
        "measurement_status": "Available" if evaluated else "No data",
        "estimated_uptime_percent": uptime(successes, evaluated),
        "evaluated_checks": evaluated,
        "successful_checks": successes,
        "failed_checks": failures,
        "skipped_checks": skipped,
        "min_successful_latency_ms": minimum_latency,
        "average_successful_latency_ms": total_latency / successes if successes else None,
        "max_successful_latency_ms": maximum_latency,
        "incident_count": incident_count,
        "closed_incident_duration_ms": total_duration,
        "observation_gap_count": gaps,
        "observation_gap_pending": observation_gap_pending,
    }
