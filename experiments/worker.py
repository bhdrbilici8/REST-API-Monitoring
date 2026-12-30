"""Run the existing monitor in a dedicated measurement process."""

import asyncio
from contextvars import ContextVar
from datetime import datetime
from time import perf_counter

import httpx

from src.alerts import send_telegram
from src.monitor import Monitor, Schedule
from src.storage import Storage
from .protocol import HOST, PORT, THRESHOLD, TIMEOUT

slot_header = ContextVar("experiment_slot")


class TrialStorage(Storage):
    def __init__(self, path):
        super().__init__(path)
        self.decision_ticks = {}

    def record_check(self, service, check):
        if check.started_at is not None:
            self.decision_ticks[service.id, check.scheduled_at] = perf_counter()
        return super().record_check(service, check)


class TrialMonitor(Monitor):
    def __init__(self, storage, client, sender):
        super().__init__(storage, client, sender)
        self.end = 0.0

    def _run_slot(self, schedule, now):
        if schedule.next_start >= self.end or now >= self.end:
            schedule.next_start = float("inf")
            return
        super()._run_slot(schedule, now)

    async def _check(self, schedule, service, scheduled_at, generation):
        marker = slot_header.set(scheduled_at)
        try:
            await super()._check(schedule, service, scheduled_at, generation)
        finally:
            slot_header.reset(marker)


async def worker(trial, database, control):
    storage = TrialStorage(database)
    try:
        services = [
            storage.create_service({
                "name": (f"Payment API ({trial.key})" if trial.group == "phone" else "Payment API")
                        if path == "/payment/health" else f"Capacity API {index:02}",
                "url": f"http://{HOST}:{PORT}{path}",
                "interval_seconds": trial.interval, "timeout_seconds": TIMEOUT,
                "slow_threshold_ms": THRESHOLD,
            })
            for index, path in enumerate(trial.paths, 1)
        ]

        async def identify_request(request):
            request.headers["X-Experiment-Slot"] = slot_header.get()

        async with httpx.AsyncClient(
            timeout=None, follow_redirects=False, trust_env=False,
            event_hooks={"request": [identify_request]},
        ) as client:
            monitor = TrialMonitor(storage, client, send_telegram if trial.group == "phone" else None)
            control.send("ready")
            while not control.poll():
                await asyncio.sleep(0.01)
            start, wall = control.recv()
            monitor.clock_anchor = (start, datetime.fromisoformat(wall))
            monitor.end = start + trial.duration
            monitor.schedules = {s.id: Schedule(s, start) for s in services}
            monitor.scheduler = asyncio.create_task(monitor._schedule_checks())
            try:
                await asyncio.sleep(max(0, monitor.end - perf_counter()))
                # Freeze new slots and drain only checks already running.
                monitor.scheduler.cancel()
                await asyncio.gather(monitor.scheduler, return_exceptions=True)
                checks = [s.check for s in monitor.schedules.values() if s.check is not None]
                await asyncio.gather(*checks)
                await monitor.alerts.close()
            finally:
                await monitor.close()
        control.send(("finished", storage.decision_ticks))
        control.recv()
    finally:
        storage.close()


def run_worker(trial, database, control):
    try:
        asyncio.run(worker(trial, database, control))
    finally:
        control.close()
