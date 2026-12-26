import asyncio
import logging
import os
from contextvars import ContextVar
from datetime import UTC, datetime
from sqlite3 import Row
from time import perf_counter

import httpx

from .storage import Storage

DELIVERY_TIMEOUT = 5
_private_request = ContextVar("private_request", default=False)


def _public_log(record: logging.LogRecord) -> bool:
    return not _private_request.get()


# HTTPX normally logs the full URL, including the bot token.
for name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy"):
    logging.getLogger(name).addFilter(_public_log)


def message_for(name: str, event: Row) -> str:
    if event["kind"] == "outage":
        if event["error_type"] == "timeout":
            reason = f"Timeout after {event['timeout_seconds']:g} seconds"
        elif event["error_type"] == "connection_failure":
            reason = "Connection failure"
        else:
            reason = f"HTTP {event['http_status']}"
        return f"{name} is unavailable.\nReason: {reason}."

    if event["kind"] == "recovery":
        duration = event["estimated_duration_ms"]
        estimate = f"{duration / 1000:.2f} seconds" if duration is not None else "unknown"
        if event["uncertain"]:
            estimate += " (uncertain)"
        lines = [f"{name} recovered.", f"Estimated outage: {estimate}."]
        if event["is_slow"]:
            lines.append("The service is still slow.")
    else:
        lines = [f"{name} is slow."]
    lines.append(f"Response time: {event['elapsed_ms']:.2f} ms.")
    if event["is_slow"]:
        lines.append(f"Threshold: {event['slow_threshold_ms']:g} ms.")
    return "\n".join(lines)


async def bot_request(token: str, method: str, body: dict) -> httpx.Response:
    marker = _private_request.set(True)
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=DELIVERY_TIMEOUT) as client:
            return await client.post(f"https://api.telegram.org/bot{token}/{method}", json=body)
    finally:
        _private_request.reset(marker)


async def send_telegram(text: str) -> httpx.Response:
    return await bot_request(
        os.environ["TELEGRAM_BOT_TOKEN"], "sendMessage",
        {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text},
    )


class Alerts:
    def __init__(self, storage: Storage, sender=None):
        self.storage = storage
        self.sender = sender
        self.tasks = set()

    def submit(self, notification_id: int, name: str) -> None:
        if self.sender is None:
            self.storage.record_delivery(notification_id, "disabled")
            return
        task = asyncio.create_task(self._deliver(notification_id, name))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _deliver(self, notification_id: int, name: str) -> None:
        started = perf_counter()
        responded_at = None
        outcome, reason = "failed", None
        try:
            text = message_for(name, self.storage.notification(notification_id))
            async with asyncio.timeout(DELIVERY_TIMEOUT):
                response = await self.sender(text)
            responded_at = datetime.now(UTC).isoformat()
            if response.is_success and response.json().get("ok") is True:
                outcome = "accepted"
            else:
                reason = f"Telegram rejected the request (HTTP {response.status_code})."
        except (TimeoutError, httpx.TimeoutException):
            reason = "Delivery timed out."
        except Exception:
            # Transport exceptions and response bodies can contain private identifiers.
            reason = "Delivery failed."
        elapsed_ms = (perf_counter() - started) * 1000
        self.storage.record_delivery(notification_id, outcome, responded_at, elapsed_ms, reason)

    async def close(self) -> None:
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
