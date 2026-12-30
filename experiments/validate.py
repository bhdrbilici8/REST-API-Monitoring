"""Validate a trial before its records can be included in the analysis."""

from collections import Counter, defaultdict
from math import isfinite


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(trial, run_id, checks, events, resources):
    expected = {(path, slot) for path in trial.paths
                for slot in range(0, trial.duration, trial.interval)}
    keys = [(row["service_path"], round(row["slot_offset_s"])) for row in checks]
    require(len(keys) == len(set(keys)) and set(keys) == expected, "Scheduled slots do not reconcile.")
    require(all(row["run_id"] == run_id for row in checks + events + resources), "Run ID mismatch.")
    require(len(events) == len(trial.windows), "Incomplete fault log.")
    for event, window in zip(events, trial.windows):
        require((event["event"], event["mode"], event["start_offset_s"], event["end_offset_s"])
                == (window.name, window.mode, window.start, window.end), "Wrong fault window.")
        require(event["service_path"] == trial.paths[0], "Wrong fault service.")
        require(0 <= event["start_marker_offset_s"] - window.start < 1
                and 0 <= event["end_marker_offset_s"] - window.end < 1,
                "A fault boundary marker was delayed or missing.")
    require([row["target_offset_s"] for row in resources] == list(range(1, trial.duration + 1)),
            "CPU or memory sample missing.")
    require(len({row["pid"] for row in resources}) == 1, "Multiple monitor PIDs sampled.")
    require(all(isfinite(r["cpu_percent"]) and r["cpu_percent"] >= 0 and r["rss_mib"] > 0
                and 0 <= r["sample_offset_s"] - r["target_offset_s"] < 1 for r in resources),
            "Invalid or delayed resource sample.")

    by_service = defaultdict(list)
    for row in checks:
        by_service[row["service_path"]].append(row)
        slot, start, end = row["slot_offset_s"], row["start_offset_s"], row["finish_offset_s"]
        arrival, decision = row["arrival_offset_s"], row["decision_offset_s"]
        require(abs(slot - round(slot)) < 0.00001, "Slot drift or clock reset.")
        require(row["interval_seconds"] == trial.interval and row["timeout_seconds"] == 5
                and row["slow_threshold_ms"] == 1000, "Unexpected check settings.")
        require(not row["observation_gap"], "Clock or scheduler observation gap.")
        if row["result"] == "Skipped":
            require(all(value is None for value in (start, end, arrival, decision)), "A skipped slot ran.")
            continue
        require(all(value is not None for value in (start, end, decision)),
                "A started check cannot be joined to its arrival and decision.")
        require(slot - 0.00001 <= start <= end
                and end <= decision + 0.00001 and start < trial.duration, "Invalid check timestamps.")
        if trial.group != "phone" and row["notification"]:
            require(row["delivery_outcome"] == "disabled", "Live delivery was enabled during a local trial.")
        if arrival is None:
            require(trial.group == "capacity" and row["result"] == "Unavailable"
                    and row["error_type"] in ("connection_failure", "timeout"),
                    "A started check cannot be joined to its arrival.")
            continue
        require(start <= arrival + 0.00001 <= end + 0.00002, "Invalid request arrival time.")
        window = trial.window_at(arrival, row["service_path"])
        require(row["event"] == (window.name if window else "")
                and row["arrival_mode"] == (window.mode if window else "normal"), "Wrong response at arrival.")
        mode = row["arrival_mode"]
        if mode == "timeout":
            require(row["error_type"] == "timeout" and row["http_status"] is None
                    and row["result"] == "Unavailable", "Wrong timeout result.")
        elif mode == "error":
            require(row["http_status"] == 500 and row["result"] == "Unavailable", "Wrong HTTP error result.")
        elif trial.group == "capacity" and row["result"] == "Unavailable":
            require(row["error_type"] in ("connection_failure", "timeout"),
                    "Unexpected HTTP failure from a healthy test path.")
        else:
            require(row["http_status"] == 200 and row["result"] in ("Normal", "Slow"),
                    "Wrong successful response.")
            if mode == "slow":
                require(row["result"] == "Slow", "Slow response fell below threshold.")

    for rows in by_service.values():
        previous = None
        for row in sorted(rows, key=lambda x: x["slot_offset_s"]):
            if row["result"] == "Skipped":
                require(previous and previous["finish_offset_s"] > row["slot_offset_s"],
                        "No in-flight check explains a skipped slot.")
            else:
                require(previous is None or previous["finish_offset_s"] <= row["start_offset_s"],
                        "Overlapping checks for the same path.")
                previous = row

    counts = Counter(row["result"] for row in checks)
    states = Counter(row["notification"] for row in checks if row["notification"])
    if trial.group == "pilot":
        require(states["recovery"] == 1 and counts["Slow"] > 0 and counts["Unavailable"] > 0,
                "The pilot did not demonstrate slow, failure and one recovery.")
    return {
        "scheduled": trial.slots, "started": len(checks) - counts["Skipped"], "skipped": counts["Skipped"],
        "successful": counts["Normal"] + counts["Slow"], "failed": counts["Unavailable"],
        "resources": len(resources), "events": len(events), "recoveries": states["recovery"],
        "within_1s": sum(0 <= r["start_offset_s"] - r["slot_offset_s"] <= 1
                         for r in checks if r["start_offset_s"] is not None),
        "completed_after_end": sum(r["finish_offset_s"] >= trial.duration
                                   for r in checks if r["finish_offset_s"] is not None),
    }
