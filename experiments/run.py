"""Drive the Stage 7 pilot and controlled measurements on one Windows PC."""

import argparse
import asyncio
import ctypes
from contextlib import closing
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
import json
import logging
import multiprocessing
import os
from pathlib import Path
import platform
import socket
import sqlite3
import subprocess
import sys
import tempfile
from time import perf_counter

import psutil
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .protocol import CAPACITY, DELAYS, HOST, INTERVALS, PHONE, PILOT, PORT, RAW, write_csv, write_json
from .validate import verify
from .worker import run_worker


async def wait_until(when):
    while (remaining := when - perf_counter()) > 0:
        await asyncio.sleep(remaining)


async def receive(connection, process, timeout):
    async with asyncio.timeout(timeout):
        while not connection.poll():
            if not process.is_alive():
                raise RuntimeError(f"Monitor exited with code {process.exitcode}.")
            await asyncio.sleep(0.01)
        return connection.recv()


def utc_text(start_utc, start_tick, at):
    return (start_utc + timedelta(seconds=at - start_tick)).isoformat(timespec="microseconds")


def host_description():
    info = {
        "os": platform.platform(),
        "python": platform.python_version(),
        "packages": {pkg: version(pkg) for pkg in ("fastapi", "uvicorn", "httpx", "psutil")},
        "sqlite": sqlite3.sqlite_version,
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_processors": psutil.cpu_count(),
        "memory_mib": round(psutil.virtual_memory().total / 2**20, 2),
        "monitor": "Dedicated worker process running the project Monitor and Storage",
        "test_api": "One separate loopback HTTP server process from the monitored worker",
        "cpu_unit": "psutil process percent, where one fully used logical CPU is 100 percent",
    }
    if sys.platform == "win32":
        output = subprocess.check_output([
            "powershell.exe", "-NoProfile", "-Command",
            "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name",
        ], text=True)
        info["cpu_model"] = output.strip()
    return info


class TrialServer:
    def __init__(self, trial, run_id):
        self.trial = trial
        self.run_id = run_id
        self.arrivals = {}
        self.origin = None
        self.app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        for path in trial.paths:
            self.app.add_api_route(path, self.health, methods=["GET"])

    async def health(self, request: Request):
        arrived = perf_counter()
        origin = self.origin
        slot = request.headers.get("X-Experiment-Slot")
        if origin is None or not slot:
            return JSONResponse({"status": "experiment request required"}, status_code=400)
        path = request.url.path
        event = self.trial.window_at(arrived - origin, path)
        mode = event.mode if event else "normal"
        key = path, slot
        if key in self.arrivals:
            raise RuntimeError("Duplicate request arrived for one slot.")
        self.arrivals[key] = (arrived, mode, event.name if event else "")
        await asyncio.sleep(DELAYS[mode])
        if mode == "error":
            return JSONResponse({"status": "unavailable"}, status_code=500)
        return {"status": "healthy"}

    async def log_windows(self, origin, start_utc, rows):
        # The effective boundaries are clock based and apply even with no incoming requests.
        for window in self.trial.windows:
            await wait_until(origin + window.start)
            row = {
                "run_id": self.run_id, "service_path": self.trial.paths[0],
                "event": window.name, "mode": window.mode,
                "start_offset_s": window.start, "end_offset_s": window.end,
                "started_at_utc": utc_text(start_utc, origin, origin + window.start),
                "ended_at_utc": utc_text(start_utc, origin, origin + window.end),
                "start_marker_offset_s": perf_counter() - origin,
                "end_marker_offset_s": "",
            }
            rows.append(row)
            await wait_until(origin + window.end)
            row["end_marker_offset_s"] = perf_counter() - origin


async def sample_resources(process, trial, run_id, origin, start_utc, rows):
    await wait_until(origin)
    process.cpu_percent()
    for second in range(1, trial.duration + 1):
        await wait_until(origin + second)
        sampled = perf_counter()
        rows.append({
            "run_id": run_id, "target_offset_s": second, "sample_offset_s": sampled - origin,
            "sampled_at_utc": utc_text(start_utc, origin, sampled),
            "cpu_percent": process.cpu_percent(), "rss_mib": process.memory_info().rss / 2**20,
            "pid": process.pid,
        })


def export_checks(database, trial_server, start_utc, decision_ticks):
    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        checks = list(connection.execute("""
            SELECT c.*, n.kind AS notification, n.decided_at AS notification_decided_at,
                   n.delivery_outcome, n.telegram_responded_at, n.delivery_elapsed_ms, n.failure_reason
              FROM checks c LEFT JOIN notifications n ON n.check_id = c.id
             ORDER BY c.scheduled_at, c.service_id
        """))
    rows = []
    matched = set()
    for check in checks:
        row = dict(check)
        path = row["url"].split(f":{PORT}", 1)[1]
        slot = row["scheduled_at"]
        arrival = trial_server.arrivals.get((path, slot))
        decision = decision_ticks.get((row["service_id"], slot))
        row.update(
            run_id=trial_server.run_id, service_path=path,
            slot_offset_s=(datetime.fromisoformat(slot) - start_utc).total_seconds(),
            arrival_offset_s=arrival[0] - trial_server.origin if arrival else None,
            arrival_mode=arrival[1] if arrival else "",
            event=arrival[2] if arrival else "",
            decision_offset_s=decision - trial_server.origin if decision is not None else None,
        )
        for source, target in (("started_at", "start_offset_s"), ("finished_at", "finish_offset_s")):
            row[target] = (datetime.fromisoformat(row[source]) - start_utc).total_seconds() if row[source] else None
        if arrival:
            matched.add((path, slot))
        rows.append(row)
    if matched != set(trial_server.arrivals):
        raise ValueError("Some requests arriving at the test server had no persisted check.")
    return rows


async def run_trial(trial, output, observer=None):
    output.mkdir()
    run_id = output.name
    print(f"START {run_id}: {trial.duration}s, {trial.interval}s interval, {len(trial.paths)} path(s).", flush=True)
    metadata = {
        "run_id": run_id, "trial_key": trial.key, "group": trial.group,
        "interval_s": trial.interval, "duration_s": trial.duration,
        "paths": list(trial.paths), "expected_slots": trial.slots, "status": "running",
    }
    write_json(output / "run.json", metadata)
    trial_server = TrialServer(trial, run_id)
    server = uvicorn.Server(uvicorn.Config(
        trial_server.app, host=HOST, port=PORT, access_log=False, log_level="warning",
        timeout_graceful_shutdown=8,
    ))
    samples, events = [], []
    checks = []
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    try:
        with tempfile.TemporaryDirectory(prefix="rest-api-trial-") as temp, socket.socket() as listener:
            database = Path(temp) / "experiment.db"
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((HOST, PORT))
            listener.listen()
            listener.setblocking(False)
            server_task = asyncio.create_task(server.serve(sockets=[listener]))
            process = context.Process(target=run_worker, args=(trial, database, child))
            tasks = []
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(0.01)
                process.start()
                child.close()
                if await receive(parent, process, 12) != "ready":
                    raise RuntimeError("The monitor did not report readiness.")
                resource_process = psutil.Process(process.pid)
                origin = perf_counter() + 1
                start_utc = datetime.now(UTC) + timedelta(seconds=origin - perf_counter())
                trial_server.origin = origin
                metadata.update(time_zero_utc=start_utc.isoformat(), monitor_pid=process.pid)
                resource_process.cpu_percent()
                write_json(output / "run.json", metadata)
                if observer:
                    observer.set_trial(trial, origin)
                parent.send((origin, start_utc.isoformat()))
                tasks = [
                    asyncio.create_task(trial_server.log_windows(origin, start_utc, events)),
                    asyncio.create_task(sample_resources(resource_process, trial, run_id, origin, start_utc, samples)),
                ]
                if observer:
                    tasks.append(asyncio.create_task(observer.observe(trial.duration)))
                await asyncio.gather(*tasks)
                outcome, ticks = await receive(parent, process, 12)
                if outcome != "finished":
                    raise RuntimeError("The monitor did not complete the trial.")
                checks = export_checks(database, trial_server, start_utc, ticks)
                parent.send("received")
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if process.pid is not None:
                    process.join(0.7)
                    if process.is_alive():
                        process.terminate()
                        process.join(5)
                    process.close()
                server.should_exit = True
                await server_task
        validation = verify(trial, run_id, checks, events, samples)
        if observer:
            observer.save(output, run_id)
        metadata.update(status="valid", validation=validation)
        print(f"VALID {run_id}: {validation}", flush=True)
        return validation
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as error:
        metadata.update(status="interrupted", reason=f"{type(error).__name__}: {error}")
        print(f"INTERRUPTED {run_id}: {metadata['reason']}", flush=True)
        raise
    finally:
        parent.close()
        child.close()
        write_csv(output / "checks.csv", checks)
        write_csv(output / "events.csv", events)
        write_csv(output / "resources.csv", samples)
        write_json(output / "run.json", metadata)


def valid_runs(root, trial):
    return sorted(path.parent for path in root.glob(f"{trial.key}-*/run.json")
                  if json.loads(path.read_text(encoding="utf-8"))["status"] == "valid")


async def run_group(trials, root, *, observer=None, retry=True):
    results = []
    for trial in trials:
        valid = valid_runs(root, trial)
        if len(valid) > 1:
            raise ValueError(f"More than one valid run for {trial.key}.")
        if valid:
            results.append(valid[0])
            continue
        for attempt in range(2 if retry else 1):
            number = 1
            while (output := root / f"{trial.key}-{number:02}").exists():
                number += 1
            try:
                await run_trial(trial, output, observer)
            except (ValueError, RuntimeError, TimeoutError, EOFError):
                if attempt or not retry:
                    raise
                print(f"Retrying {trial.key} after keeping the interrupted records.", flush=True)
            else:
                results.append(output)
                break
    return results


def keep_awake(enable):
    if sys.platform == "win32":
        flags = 0x80000000 | (1 if enable else 0)
        if not ctypes.windll.kernel32.SetThreadExecutionState(flags):
            raise OSError("Could not update the Windows sleep request.")


async def main(group):
    RAW.mkdir(parents=True, exist_ok=True)
    environment = RAW / "environment.json"
    if not environment.exists():
        write_json(environment, host_description())
    if group in ("all", "pilot"):
        # Keep the pilot outside the measurement tree. Retain only validation totals.
        with tempfile.TemporaryDirectory(prefix="rest-api-pilot-") as folder:
            result = await run_trial(PILOT, Path(folder) / "pilot-01")
        write_json(RAW / "pilot_validation.json", {"completed_at_utc": datetime.now(UTC).isoformat(),
                   "duration_s": 120, "interval_s": 5, "validation": result})
    if group in ("all", "intervals", "capacity"):
        if not (RAW / "pilot_validation.json").is_file():
            raise RuntimeError("A validated pilot is required.")
    if group in ("all", "intervals"):
        print("Interval order: " + ", ".join(trial.key for trial in INTERVALS), flush=True)
        await run_group(INTERVALS, RAW)
        print("VALID interval group: eight verified trials.", flush=True)
    if group in ("all", "capacity"):
        await run_group(CAPACITY, RAW)
        print("VALID capacity group: four verified trials.", flush=True)
    if group == "phone":
        from .phone import run_phone
        await run_phone(PHONE, RAW)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=["all", "pilot", "intervals", "capacity", "phone"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    keep_awake(True)
    try:
        asyncio.run(main(args.group))
    finally:
        keep_awake(False)
