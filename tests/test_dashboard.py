import asyncio
import io
import os
import sqlite3
import unittest
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx

from src.alerts import Alerts
from src.main import configured_sender, create_app
from src.metrics import classify_check
from src.setup_telegram import configure
from src.storage import Check, Storage
from tests.test_monitor import PRODUCT_URL, settings


class WindowTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.storage = Storage(Path(folder) / "window.db")
        self.addCleanup(self.storage.close)
        self.service = self.storage.create_service(settings())
        self.now = datetime(2026, 2, 15, 12, tzinfo=UTC)

    def record(self, seconds_ago, status=200, elapsed=120, error=None):
        start = self.now - timedelta(seconds=seconds_ago)
        result, reason = classify_check(status, elapsed, 1000, error)
        return self.storage.record_check(self.service, Check(
            scheduled_at=start.isoformat(), started_at=start.isoformat(),
            finished_at=(start + timedelta(milliseconds=elapsed)).isoformat(),
            result=result, elapsed_ms=elapsed, http_status=status, error_type=reason,
        ))

    def detail(self):
        return self.storage.dashboard_service(self.service, self.now, detail=True)

    def test_window_boundaries_and_slow_success(self):
        self.record(604801, 500)
        self.record(604800, 500)
        self.record(86401, 200, 10)
        self.record(86400, 200, 2500)
        self.record(10, 200, 120)
        self.record(-1, 200, 1)
        detail = self.detail()
        self.assertEqual(detail["evaluated_checks"], 4)
        self.assertEqual(detail["successful_checks"], 3)
        self.assertEqual(detail["estimated_uptime_percent"], 75)
        self.assertEqual(detail["min_successful_latency_ms"], 120)
        self.assertEqual(detail["average_successful_latency_ms"], 1310)
        self.assertEqual(detail["max_successful_latency_ms"], 2500)
        self.assertEqual([p["result"] for p in detail["chart"]], ["Slow", "Normal"])
        self.assertEqual(detail["observed_from"], (self.now - timedelta(days=7)).isoformat())

    def test_incident_clipped_to_week_and_open_incident_excluded_from_duration(self):
        self.record(604900, 500)
        self.record(604850)
        self.record(604820, 500)
        self.record(604770)
        self.record(20, 500)
        detail = self.detail()
        self.assertEqual(detail["incident_count"], 2)
        self.assertEqual(detail["closed_incident_duration_ms"], 30000)
        self.assertEqual(detail["open_incidents"], 1)
        self.assertIsNone(detail["incidents"][0]["window_duration_ms"])

    def test_recovery_exactly_at_week_start_has_no_overlap(self):
        self.record(604805, 500)
        boundary = self.now - timedelta(days=7)
        stamp = boundary.isoformat(timespec="microseconds")
        self.storage.record_check(self.service, Check(stamp, "Normal", stamp, stamp, 200, 120))
        data = self.detail()
        self.assertEqual(data["incident_count"], 0)
        self.assertEqual(data["successful_checks"], 1)
        self.assertEqual(data["closed_incident_duration_ms"], 0)

    def test_skips_gaps_timeout_and_interval_change(self):
        self.record(60)
        self.storage.record_check(self.service, Check((self.now - timedelta(seconds=55)).isoformat(), "Skipped"))
        self.storage.mark_observation_gap()
        self.service = self.storage.update_service(self.service.id, settings(interval_seconds=10))
        self.record(30, None, 5000, "timeout")
        self.record(10)
        detail = self.detail()
        self.assertTrue(detail["interval_changed"])
        self.assertEqual((detail["observation_gap_count"], detail["skipped_checks"]), (1, 1))
        self.assertTrue(detail["chart"][2]["observation_gap"])
        self.assertIsNone(detail["chart"][2]["elapsed_ms"])
        self.assertEqual(detail["errors"][0]["error_type"], "timeout")
        self.assertEqual(detail["average_successful_latency_ms"], 120)
        self.assertEqual(detail["evaluated_checks"], 3)
        self.assertTrue(detail["incidents"][0]["uncertain"])

    def test_five_checks_in_dashboard(self):
        self.record(30)
        self.record(25, 200, 2500)
        self.record(20, 500, 350)
        self.record(15, None, 5000, "timeout")
        self.record(10, 200, 145)
        data = self.detail()
        self.assertEqual((data["evaluated_checks"], data["successful_checks"]), (5, 3))
        self.assertEqual(data["estimated_uptime_percent"], 60)
        self.assertEqual(data["incident_count"], 1)
        self.assertEqual(data["min_successful_latency_ms"], 120)
        self.assertAlmostEqual(data["average_successful_latency_ms"], 921.67, places=2)
        self.assertEqual(data["max_successful_latency_ms"], 2500)
        decisions = self.storage.connection.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
        self.assertEqual(decisions, 3)


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "monitor.db"

    @asynccontextmanager
    async def client(self, handler, sender=None):
        app = create_app(self.path, httpx.MockTransport(handler), sender=sender)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            yield client

    async def test_empty_dashboard_and_local_files(self):
        async with self.client(lambda request: httpx.Response(200)) as client:
            for path, content in (("/", "API Monitoring Dashboard"), ("/static/app.js", "drawChart"),
                                  ("/static/style.css", ".summary"), ("/docs", "Swagger UI")):
                response = await client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(content, response.text)
            data = (await client.get("/dashboard")).json()
            self.assertEqual(data["services"], [])
            self.assertEqual(sum(data["counts"].values()), 0)

    async def test_pending_summary_edit_delete_and_passive_refresh(self):
        release = asyncio.Event()
        calls = []

        async def handler(request):
            calls.append(request.url.path)
            await release.wait()
            return httpx.Response(500 if "payment" in request.url.path else 200)

        async with self.client(handler) as client:
            payment = (await client.post("/services", json=settings())).json()
            await client.post("/services", json=settings(PRODUCT_URL))
            data = (await client.get("/dashboard")).json()
            self.assertEqual(data["counts"], {"Total Services": 2, "Normal": 0, "Slow": 0, "Unavailable": 0})
            self.assertEqual(data["services"][0]["status"], "Pending")
            self.assertIsNone(data["services"][0]["estimated_uptime_percent"])
            release.set()
            async with asyncio.timeout(2):
                while True:
                    data = (await client.get("/dashboard")).json()
                    if data["counts"]["Unavailable"] and data["counts"]["Normal"]:
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(data["counts"], {"Total Services": 2, "Normal": 1, "Slow": 0, "Unavailable": 1})
            service_id = payment["id"]
            path = f"/services/{service_id}"
            await client.put(path, json={**settings(), "name": "Updated"})
            detail = (await client.get(f"/dashboard/{service_id}")).json()["service"]
            self.assertEqual(detail["name"], "Updated")
            self.assertEqual(len(calls), 2)
            await client.delete(path)
            self.assertEqual((await client.get(f"/dashboard/{service_id}")).status_code, 404)
            self.assertEqual(len((await client.get(path + "/checks")).json()), 1)
            self.assertEqual((await client.get("/dashboard")).json()["counts"]["Total Services"], 1)

    async def test_notification_transitions_and_slow_recovery(self):
        storage = Storage(self.path)
        self.addCleanup(storage.close)
        service = storage.create_service(settings())
        sender = AsyncMock(return_value=httpx.Response(200, json={"ok": True}))
        alerts = Alerts(storage, sender)
        start = datetime.now(UTC)
        for index, result in enumerate(["Slow", "Slow", "Unavailable", "Unavailable", "Slow", "Slow"]):
            stamp = (start + timedelta(seconds=5 * index)).isoformat()
            slow = result == "Slow"
            event = storage.record_check(service, Check(
                stamp, result, stamp, stamp, 200 if slow else 500, 2500 if slow else 350,
                None if slow else "http_error",
            ))
            if event is not None:
                alerts.submit(event, service.name)
        await alerts.close()
        messages = [call.args[0] for call in sender.await_args_list]
        self.assertEqual(len(messages), 3)
        self.assertIn("Threshold: 1000 ms", messages[0])
        self.assertIn("HTTP 500", messages[1])
        self.assertIn("still slow", messages[2])
        self.assertIn("10.00 seconds", messages[2])
        rows = storage.connection.execute("SELECT * FROM notifications").fetchall()
        self.assertTrue(all(row["delivery_outcome"] == "accepted" and row["telegram_responded_at"] for row in rows))

    async def test_missing_credentials_and_no_replay_after_restart(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}):
            self.assertIsNone(configured_sender())
        async with self.client(lambda request: httpx.Response(500)) as client:
            await client.post("/services", json=settings())
            await self.wait_for_checks(client, 1)
        sender = AsyncMock()
        async with self.client(lambda request: httpx.Response(500), sender) as client:
            await self.wait_for_checks(client, 2)
        sender.assert_not_awaited()
        with closing(sqlite3.connect(self.path)) as database:
            self.assertEqual(database.execute("SELECT delivery_outcome FROM notifications").fetchall(), [("disabled",)])

    async def test_previous_database_upgrade_keeps_decisions_without_replay(self):
        storage = Storage(self.path)
        service = storage.create_service(settings())
        stamp = datetime.now(UTC).isoformat()
        storage.record_check(service, Check(stamp, "Unavailable", stamp, stamp, 500, 350, "http_error"))
        with storage.connection:
            for column in ("delivery_outcome", "telegram_responded_at", "delivery_elapsed_ms", "failure_reason"):
                storage.connection.execute(f"ALTER TABLE notifications DROP COLUMN {column}")
        storage.close()
        sender = AsyncMock()
        async with self.client(lambda request: httpx.Response(500), sender) as client:
            await self.wait_for_checks(client, 2)
        sender.assert_not_awaited()
        with closing(sqlite3.connect(self.path)) as database:
            rows = database.execute("SELECT kind, delivery_outcome FROM notifications").fetchall()
            self.assertEqual(rows, [("outage", "unattempted")])
            self.assertEqual(database.execute("PRAGMA foreign_key_check").fetchall(), [])

    async def test_hidden_setup_requires_local_confirmation_and_private_match(self):
        code = os.urandom(4).hex()
        token = os.urandom(24).hex()
        chat = int.from_bytes(os.urandom(4))
        updates = [{"message": {"chat": {"type": kind, "id": chat + index}, "text": "/start " + code}}
                   for index, kind in enumerate(("private", "group"))]
        reply = httpx.Response(200, json={"ok": True, "result": updates})
        with (
            patch.dict(os.environ, clear=True),
            patch("src.setup_telegram.getpass", return_value=token),
            patch("src.setup_telegram.secrets.token_hex", return_value=code),
            patch("src.setup_telegram.bot_request", AsyncMock(return_value=reply)) as request,
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=["", "NO", "", "YES"]),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertFalse(await configure())
            self.assertNotIn("TELEGRAM_CHAT_ID", os.environ)
            self.assertTrue(await configure())
            self.assertTrue(os.environ["TELEGRAM_CHAT_ID"] == str(chat))
            self.assertTrue(os.environ["TELEGRAM_BOT_TOKEN"] == token)
            self.assertTrue(all(call.args[1] == "getUpdates" for call in request.await_args_list))
            self.assertFalse(token in output.getvalue() or str(chat) in output.getvalue())

    async def wait_for_checks(self, client, count):
        async with asyncio.timeout(3):
            while len((await client.get("/services/1/checks")).json()) < count:
                await asyncio.sleep(0.01)

    async def test_failed_delivery_does_not_stop_monitoring(self):
        sender = AsyncMock(side_effect=RuntimeError("private diagnostic"))
        async with self.client(lambda request: httpx.Response(500), sender) as client:
            await client.post("/services", json=settings(interval_seconds=0.1))
            await self.wait_for_checks(client, 3)
        sender.assert_awaited_once()
        with closing(sqlite3.connect(self.path)) as database:
            outcome, reason = database.execute("SELECT delivery_outcome, failure_reason FROM notifications").fetchone()
            self.assertEqual((outcome, reason), ("failed", "Delivery failed."))

    async def test_rejection_and_timeout_are_sanitised(self):
        storage = Storage(self.path)
        self.addCleanup(storage.close)
        service = storage.create_service(settings())
        stamp = datetime.now(UTC).isoformat()
        event = storage.record_check(service, Check(stamp, "Unavailable", stamp, stamp, 500, 350, "http_error"))
        rejected = AsyncMock(return_value=httpx.Response(403, json={"ok": False, "description": "private"}))
        alerts = Alerts(storage, rejected)
        alerts.submit(event, service.name)
        await alerts.close()
        row = storage.connection.execute("SELECT * FROM notifications").fetchone()
        self.assertIsNotNone(row["telegram_responded_at"])
        self.assertEqual(row["failure_reason"], "Telegram rejected the request (HTTP 403).")

        async def blocked(_text):
            await asyncio.sleep(2)

        recovery = storage.record_check(service, Check(stamp, "Normal", stamp, stamp, 200, 120))
        alerts = Alerts(storage, blocked)
        with patch("src.alerts.DELIVERY_TIMEOUT", 0.05):
            alerts.submit(recovery, service.name)
            await alerts.close()
        row = storage.connection.execute("SELECT * FROM notifications WHERE id = ?", (recovery,)).fetchone()
        self.assertIsNone(row["telegram_responded_at"])
        self.assertEqual(row["failure_reason"], "Delivery timed out.")
