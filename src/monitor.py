import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter

import httpx

from .alerts import Alerts
from .metrics import classify_check
from .storage import Check, Service, Storage

logger = logging.getLogger(__name__)
CLOCK_SAMPLE_SECONDS = 1.0
CLOCK_GAP_SECONDS = 3.0


@dataclass
class Schedule:
    service: Service
    next_start: float
    check: asyncio.Task[None] | None = None
    check_generation: int = 0
    last_finished: float | None = None


class Monitor:
    def __init__(self, storage: Storage, client: httpx.AsyncClient, sender=None):
        self.storage = storage
        self.alerts = Alerts(storage, sender)
        self.client = client
        self.schedules: dict[int, Schedule] = {}
        self.changed = asyncio.Event()
        self.scheduler: asyncio.Task[None] | None = None
        self.clock_sample = (perf_counter(), datetime.now(UTC))
        self.clock_anchor = self.clock_sample
        self.generation = 0

    def start(self) -> None:
        if self.scheduler is not None:
            return
        self.storage.mark_observation_gap()
        for service in self.storage.active_services():
            self.set_service(service)
        self.scheduler = asyncio.create_task(self._schedule_checks())

    async def close(self) -> None:
        tasks = [schedule.check for schedule in self.schedules.values() if schedule.check is not None]
        if self.scheduler is not None:
            tasks.append(self.scheduler)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.alerts.close()
        self.schedules.clear()
        self.scheduler = None

    def set_service(self, service: Service) -> None:
        schedule = self.schedules.get(service.id)
        if schedule is None:
            self.schedules[service.id] = Schedule(service, perf_counter())
        else:
            if service.interval_seconds != schedule.service.interval_seconds:
                schedule.next_start = perf_counter() + service.interval_seconds
            schedule.service = service
        self.changed.set()

    async def remove_service(self, service_id: int) -> None:
        schedule = self.schedules.pop(service_id, None)
        self.changed.set()
        if schedule is not None and schedule.check is not None:
            schedule.check.cancel()
            await asyncio.gather(schedule.check, return_exceptions=True)

    def _observe_clock(self) -> float:
        now, wall_time = perf_counter(), datetime.now(UTC)
        previous, previous_wall = self.clock_sample
        self.clock_sample = now, wall_time
        elapsed = now - previous
        wall_elapsed = (wall_time - previous_wall).total_seconds()
        if elapsed > CLOCK_GAP_SECONDS or abs(wall_elapsed - elapsed) > CLOCK_GAP_SECONDS:
            self.storage.mark_observation_gap()
            self.clock_anchor = self.clock_sample
            self.generation += 1
            # Cancel samples that span a pause and resume without replaying missed slots.
            current = asyncio.current_task()
            for schedule in self.schedules.values():
                schedule.next_start = now
                if schedule.check is not None and schedule.check is not current:
                    schedule.check.cancel()
            self.changed.set()
        return now

    def _utc_timestamp(self, timestamp: float) -> str:
        # Use the same clock conversion for planned and observed times.
        origin, utc_origin = self.clock_anchor
        return (utc_origin + timedelta(seconds=timestamp - origin)).isoformat(timespec="microseconds")

    async def _schedule_checks(self) -> None:
        while True:
            self.changed.clear()
            now = self._observe_clock()
            next_wake = now + CLOCK_SAMPLE_SECONDS
            for schedule in self.schedules.values():
                if schedule.check is not None and schedule.check.done():
                    schedule.check = None
                if schedule.check is not None and schedule.check_generation != self.generation:
                    continue
                if schedule.next_start <= now:
                    self._run_slot(schedule, now)
                next_wake = min(next_wake, schedule.next_start)
            delay = next_wake - perf_counter()
            if delay <= 0:
                await asyncio.sleep(0.001)
                continue
            try:
                async with asyncio.timeout(delay):
                    await self.changed.wait()
            except TimeoutError:
                pass

    def _run_slot(self, schedule: Schedule, now: float) -> None:
        service = schedule.service
        planned = schedule.next_start
        if planned + service.interval_seconds <= now:
            self.storage.mark_observation_gap(service.id)
            planned = now - (now - planned) % service.interval_seconds
        schedule.next_start = planned + service.interval_seconds
        scheduled_at = self._utc_timestamp(planned)
        if schedule.check is not None or (schedule.last_finished is not None and schedule.last_finished > planned):
            self.storage.record_check(service, Check(scheduled_at, "Skipped"))
            return

        schedule.check_generation = self.generation
        schedule.check = asyncio.create_task(self._check(schedule, service, scheduled_at, self.generation))
        schedule.check.add_done_callback(self._check_finished)

    def _check_finished(self, task: asyncio.Task[None]) -> None:
        self.changed.set()
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Could not complete a monitoring check.", exc_info=error)

    async def _check(self, schedule: Schedule, service: Service, scheduled_at: str, generation: int) -> None:
        started = self._observe_clock()
        if generation != self.generation:
            return
        http_status = None
        error_type = None
        try:
            async with asyncio.timeout(service.timeout_seconds):
                async with self.client.stream("GET", service.url) as response:
                    http_status = response.status_code
                    await response.aread()
        except (TimeoutError, httpx.TimeoutException):
            error_type = "timeout"
        except httpx.RequestError:
            error_type = "connection_failure"

        finished = self._observe_clock()
        if generation != self.generation:
            return
        schedule.last_finished = finished
        elapsed_ms = (finished - started) * 1000
        result, error_type = classify_check(http_status, elapsed_ms, service.slow_threshold_ms, error_type)
        notification_id = self.storage.record_check(
            service,
            Check(
                scheduled_at=scheduled_at,
                started_at=self._utc_timestamp(started),
                finished_at=self._utc_timestamp(finished),
                http_status=http_status,
                elapsed_ms=elapsed_ms,
                result=result,
                error_type=error_type,
            ),
        )
        if notification_id is not None:
            self.alerts.submit(notification_id, service.name)
