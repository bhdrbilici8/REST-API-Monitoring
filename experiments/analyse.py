"""Validate recorded trials and export Stage 7 tables and figures."""

from datetime import datetime
from statistics import fmean

from .protocol import CAPACITY, INTERVALS, PHONE, RAW, RESULTS, read_csv, write_csv
from .validate import verify

NUMERIC_CHECKS = {
    "slot_offset_s", "arrival_offset_s", "decision_offset_s", "start_offset_s", "finish_offset_s",
    "interval_seconds", "timeout_seconds", "slow_threshold_ms", "elapsed_ms", "observation_gap",
    "http_status", "service_id",
}
NUMERIC_EVENTS = {"start_offset_s", "end_offset_s", "start_marker_offset_s", "end_marker_offset_s"}
NUMERIC_RESOURCES = {"target_offset_s", "sample_offset_s", "cpu_percent", "rss_mib", "pid"}


def numeric(rows, fields):
    return [{key: (float(value) if value else None) if key in fields else value
             for key, value in row.items()} for row in rows]


def load_trial(trial, *, optional=False):
    import json

    paths = sorted(RAW.glob(f"{trial.key}-*/run.json"))
    accepted = []
    for path in paths:
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta["status"] == "valid":
            accepted.append((path.parent, meta))
    if len(accepted) != 1:
        if not accepted and optional:
            return None
        raise ValueError(f"{trial.key}: expected exactly one valid trial, found {len(accepted)}.")
    folder, info = accepted[0]
    checks = numeric(read_csv(folder / "checks.csv"), NUMERIC_CHECKS)
    events = numeric(read_csv(folder / "events.csv"), NUMERIC_EVENTS)
    resources = numeric(read_csv(folder / "resources.csv"), NUMERIC_RESOURCES)
    validated = verify(trial, info["run_id"], checks, events, resources)
    if validated != info["validation"]:
        raise ValueError(f"{folder.name}: current records do not match their original validation.")
    return folder, info, checks, events, resources


def interval_tables():
    runs, detections = [], []
    for trial in INTERVALS:
        _, info, checks, events, resources = load_trial(trial)
        run_id = info["run_id"]
        runs.append({
            "run_id": run_id, "round": trial.group, "interval_s": trial.interval,
            "duration_s": trial.duration, **info["validation"],
            "nominal_starts_per_day": 86400 // trial.interval,
            "overran_next_slot": sum(
                r["finish_offset_s"] > r["slot_offset_s"] + trial.interval
                for r in checks if r["finish_offset_s"] is not None
            ),
            "mean_cpu_percent": round(fmean(r["cpu_percent"] for r in resources), 4),
            "mean_rss_mib": round(fmean(r["rss_mib"] for r in resources), 4),
            "peak_rss_mib": round(max(r["rss_mib"] for r in resources), 4),
        })
        for event in events:
            if event["mode"] == "slow":
                continue
            failures = [
                r for r in checks
                if r["result"] == "Unavailable" and r["event"] == event["event"]
                and r["service_path"] == event["service_path"]
                and event["start_offset_s"] <= r["arrival_offset_s"] < event["end_offset_s"]
            ]
            first = min(failures, key=lambda r: r["decision_offset_s"], default=None)
            detections.append({
                "run_id": run_id, "round": trial.group, "interval_s": trial.interval,
                "event": event["event"], "fault_start_s": event["start_offset_s"],
                "fault_end_s": event["end_offset_s"], "matching_failures": len(failures),
                "first_failed_slot_s": first["slot_offset_s"] if first else None,
                "request_arrival_s": round(first["arrival_offset_s"], 6) if first else None,
                "failure_decision_s": round(first["decision_offset_s"], 6) if first else None,
                "delay_s": round(first["decision_offset_s"] - event["start_offset_s"], 6) if first else None,
                "status": "Detected" if first else "Missed",
            })
    short = []
    for interval in (5, 15, 30, 60):
        by_round = {r["round"]: r["status"] for r in detections
                    if r["interval_s"] == interval and r["event"] == "Short outage"}
        if set(by_round) != {"A", "B"}:
            raise ValueError("Expected two short outages per interval.")
        count = sum(status == "Detected" for status in by_round.values())
        short.append({"interval_s": interval, "round_A": by_round["A"], "round_B": by_round["B"],
                      "detected": count, "injected": 2, "detection_percent": count * 50})
    return runs, detections, short


def capacity_table():
    rows = []
    for trial in CAPACITY:
        _, info, checks, _, _ = load_trial(trial)
        stats = info["validation"]
        starts = [r for r in checks if r["start_offset_s"] is not None]
        timely = stats["within_1s"] / len(starts) if starts else 0
        passed = stats["skipped"] == 0 and stats["successful"] == trial.slots and timely >= .95
        rows.append({"run_id": info["run_id"], "paths": len(trial.paths),
                     "duration_s": trial.duration, "interval_s": trial.interval, "slots_per_path": 12,
                     **stats, "within_1s_percent": round(100 * timely, 3),
                     "connection_failures": sum(r["error_type"] == "connection_failure" for r in checks),
                     "timeouts": sum(r["error_type"] == "timeout" for r in checks),
                     "verdict": "Pass" if passed else "Fail"})
    return rows


def phone_table():
    rows = []
    for trial in PHONE:
        saved = load_trial(trial, optional=True)
        if saved is None:
            exists = any(RAW.glob(f"{trial.key}-*/run.json"))
            rows.append({"cycle": trial.key, "visibility": "Unverified", "cycle_status": (
                "Interrupted" if exists else "Pending")})
            continue
        folder, info, checks, events, _ = saved
        recorded = {r["kind"]: r for r in read_csv(folder / "phone.csv")}
        run_start = datetime.fromisoformat(info["time_zero_utc"])
        fault = events[0]
        row = {"cycle": trial.key, "run_id": folder.name, "cycle_status": "Completed",
               "fault_start_s": fault["start_offset_s"], "fault_end_s": fault["end_offset_s"],
               "stopwatch_resolution_s": recorded["outage"]["display_resolution_s"]}
        for kind, origin in (("outage", fault["start_offset_s"]), ("recovery", fault["end_offset_s"])):
            matches = [r for r in checks if r["notification"] == kind]
            match = matches[0] if len(matches) == 1 else None
            mark = recorded[kind]["observed_offset_s"]
            observed = float(mark) if mark else None
            accepted_at = match["telegram_responded_at"] if match and match["delivery_outcome"] == "accepted" else ""
            row[f"{kind}_api_outcome"] = match["delivery_outcome"] if match else "Unexpected alert count"
            row[f"{kind}_api_accepted_at_utc"] = accepted_at
            row[f"{kind}_api_delay_s"] = round((datetime.fromisoformat(accepted_at) - run_start).total_seconds()
                                               - origin, 3) if accepted_at else None
            valid_mark = (
                observed is not None and match and match["decision_offset_s"] <= observed
                and origin <= observed < trial.duration
            )
            row[f"{kind}_visible_delay_s"] = round(observed - origin, 1) if valid_mark else None
            row[f"{kind}_visibility"] = "Observed" if valid_mark else "Unverified"
        row["visibility"] = row["outage_visibility"]
        rows.append(row)
    return rows


def plots(runs, detections, short):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    intervals = (5, 15, 30, 60)
    colors = {"A": "#165486", "B": "#a2411b"}
    indexed = {(r["round"], r["interval_s"]): r for r in runs}

    def save(fig, name):
        fig.tight_layout()
        fig.savefig(RESULTS / f"{name}.png", dpi=180, facecolor="white")
        plt.close(fig)

    for name, label, fields in (
        ("cpu_by_interval", "Mean monitor CPU (%)", [("mean_cpu_percent", "Mean")]),
        ("memory_by_interval", "Monitor resident memory (MiB)",
         [("mean_rss_mib", "Mean"), ("peak_rss_mib", "Peak")]),
    ):
        fig, ax = plt.subplots(figsize=(7.2, 3.9))
        for group in colors:
            for field, metric in fields:
                ax.plot(range(4), [indexed[group, i][field] for i in intervals],
                        label=f"Round {group} {metric}", marker="o" if metric == "Mean" else "s",
                        color=colors[group], linestyle="-" if metric == "Mean" else "--")
        ax.set(xlabel="Polling interval (s)", ylabel=label, ylim=(0, None))
        ax.set_xticks(range(4), labels=intervals)
        ax.grid(axis="y", alpha=.25)
        ax.legend(frameon=False)
        save(fig, name)

    events = ("Short outage", "Longer outage", "Timeout condition")
    fig, panels = plt.subplots(1, 3, figsize=(11, 4), sharey=True)
    max_delay = max((r["delay_s"] for r in detections if r["delay_s"] is not None), default=1)
    miss_line = max_delay * 1.17
    for event, ax in zip(events, panels):
        for group, shift in (("A", -.10), ("B", .10)):
            for row in detections:
                if row["event"] != event or row["round"] != group:
                    continue
                missed = row["delay_s"] is None
                ax.scatter(intervals.index(row["interval_s"]) + shift,
                           miss_line if missed else row["delay_s"],
                           marker="x" if missed else "o", color=colors[group])
        ax.set_title(event)
        ax.set_xticks(range(4), labels=intervals)
        ax.set_xlabel("Polling interval (s)")
        ax.axhline(miss_line, color="#BBBBBB", linewidth=.8, linestyle=":")
        ax.set_ylim(-max_delay * .06, miss_line * 1.11)
        ax.set_xlim(-.34, 3.34)
        ax.grid(axis="y", alpha=.2)
    panels[0].set_ylabel("Detection delay (s)")
    panels[-1].text(3.30, miss_line, " Missed", va="center", ha="left", fontsize=8)
    fig.suptitle("Detection delay by event   |   Blue: Round A   Orange: Round B   ×: Missed")
    save(fig, "detection_by_interval")

    fig, ax = plt.subplots(figsize=(7, 3.8))
    bars = ax.bar(range(4), [r["detected"] for r in short], width=.55, color=colors["A"])
    ax.bar_label(bars, labels=[f"{r['detected']}/2 ({r['detection_percent']}%)" for r in short],
                 padding=4)
    ax.set(xlabel="Polling interval (s)", ylabel="Short outages detected", ylim=(0, 2.45))
    ax.set_xticks(range(4), labels=intervals)
    ax.set_yticks([0, 1, 2])
    ax.grid(axis="y", alpha=.25)
    save(fig, "short_outage_detection")


def markdown_summary(runs, detections, short, capacity, phone):
    highest = max((r["paths"] for r in capacity if r["verdict"] == "Pass"), default=None)
    missed = [f"{r['round']} at {r['interval_s']} s ({r['event'].lower()})"
              for r in detections if r["status"] == "Missed"]
    local = [
        "# Stage 7 measurement results",
        "",
        "The two minute pilot passed the validation checks. Its samples were discarded before analysis.",
        "",
        "## 1. Outage detection delay",
        "",
        "| Interval (s) | Round A short / longer / timeout (s) | Round B short / longer / timeout (s) |",
        "| --- | --- | --- |",
    ]
    for i in (5, 15, 30, 60):
        values = [" / ".join("Missed" if r["delay_s"] is None else f"{r['delay_s']:.3f}"
                             for r in detections if r["interval_s"] == i and r["round"] == group)
                  for group in ("A", "B")]
        local.append(f"| {i} | {values[0]} | {values[1]} |")
    local.extend(["", f"Missed events ({len(missed)} of {len(detections)}): "
                  + ("; ".join(missed) or "None") + ".", ""])
    for group in ("A", "B"):
        measurements = [r["delay_s"] for r in detections if r["round"] == group and r["delay_s"] is not None]
        span = (f" Delays among detected events ranged from {min(measurements):.3f} "
                f"to {max(measurements):.3f} s.") if measurements else ""
        local.append(f"Round {group} detected {len(measurements)} of 12 fault windows." + span)
    local.extend([
        "", "## 2. Monitor CPU and RAM", "",
        "| Round | Interval (s) | Started / skipped | Mean CPU (%) | Mean / peak RSS (MiB) |",
        "| --- | --- | --- | --- | --- |",
    ])
    for r in runs:
        local.append(f"| {r['round']} | {r['interval_s']} | {r['started']} / {r['skipped']} | "
                     f"{r['mean_cpu_percent']:.4f} | {r['mean_rss_mib']:.2f} / {r['peak_rss_mib']:.2f} |")
    local.append("")
    for group in ("A", "B"):
        local_runs = [r for r in runs if r["round"] == group]
        cpu = [r["mean_cpu_percent"] for r in local_runs]
        rss = [r["mean_rss_mib"] for r in local_runs]
        local.append(f"Round {group} mean CPU ranged from {min(cpu):.4f}% to {max(cpu):.4f}%. "
                     f"Mean resident memory ranged from {min(rss):.2f} to {max(rss):.2f} MiB.")
    local.extend(["", "CPU samples measure the monitor process. One fully used logical CPU counts as 100 percent.",
                  "Resource values include instrumentation in the monitor worker. The test server runs separately.",
                  "", "## 3. Detection of the 10 second outage", ""])
    for r in short:
        local.append(f"* {r['interval_s']} s: {r['detected']}/2 ({r['detection_percent']}%). "
                     f"Round A {r['round_A'].lower()}, Round B {r['round_B'].lower()}.")
    local.extend(["", "## 4. Concurrent monitoring capacity", "",
                  f"Highest passing count tested on this PC: {highest if highest is not None else 'None'}. "
                  "The distinct local URLs share one test server.", "",
                   "| Paths | Starts / scheduled | Successful | Failed | Skipped | Starts within 1 s | Verdict |",
                  "| --- | --- | --- | --- | --- | --- | --- |"])
    for r in capacity:
        local.append(f"| {r['paths']} | {r['started']} / {r['scheduled']} | {r['successful']} | "
                     f"{r['failed']} | {r['skipped']} | {r['within_1s_percent']:.2f}% | {r['verdict']} |")
    for r in capacity:
        if r["failed"]:
            local.extend(["", f"At {r['paths']} paths the failed check count was {r['failed']}. "
                         f"Connection errors: {r['connection_failures']}. Timeouts: {r['timeouts']}."])
    local.extend(["", "## 5. Visible Telegram alert delay", "",
                  "| Cycle | Telegram API acceptance after fault onset (s) | Visible on phone after fault onset (s) |",
                  "| --- | --- | --- |"])
    for r in phone:
        accepted = r.get("outage_api_delay_s")
        visible = r.get("outage_visible_delay_s")
        local.append(f"| {r['cycle']} | {f'{accepted:.3f}' if accepted is not None else 'Unverified'} | "
                     f"{f'{visible:.1f}' if visible is not None else 'Unverified'} |")
    local.extend(["", "Phone observations use one shared stopwatch. Display resolution is 0.1 s and operator reaction "
                  "time is included. The raw logs retain recovery observations and API outcomes separately.",
                  "", "## Scope of the evidence", "",
                  "The results describe two short runs per interval on one PC with controlled local faults. Capacity "
                  "describes the passing path counts tested on one local server. Longer operation, other computers and "
                  "independent remote servers were outside the measurement scope.", ""])
    (RESULTS / "summary.md").write_text("\n".join(local), encoding="utf-8")


def main():
    runs, detections, short = interval_tables()
    capacity = capacity_table()
    phone = phone_table()
    RESULTS.mkdir(exist_ok=True)
    for name, rows in (("interval_runs", runs), ("detection_delays", detections),
                       ("short_outage_detection", short), ("capacity", capacity), ("phone_timing", phone)):
        write_csv(RESULTS / f"{name}.csv", rows)
    markdown_summary(runs, detections, short, capacity, phone)
    plots(runs, detections, short)
    print(f"Verified {len(runs)} interval trials, {len(capacity)} capacity trials; "
          f"{sum(row['visibility'] == 'Observed' for row in phone)} of 3 phone delays observed.")


if __name__ == "__main__":
    main()
