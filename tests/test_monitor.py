import asyncio
import sqlite3
import unittest
from contextlib import asynccontextmanager, closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from src.main import create_app
from src.monitor import CLOCK_GAP_SECONDS, Monitor
from src.storage import Storage
from tests.demo_api import app as demo_api

PAYMENT_URL = "http://127.0.0.1:8001/payment/health"
PRODUCT_URL = "http://127.0.0.1:8001/product/health"


def settings(url=PAYMENT_URL, interval_seconds=5, timeout_seconds=5, slow_threshold_ms=1000):
    return {
        "name": "Payment API" if url == PAYMENT_URL else "Product API",
        "url": url,
        "interval_seconds": interval_seconds,
        "timeout_seconds": timeout_seconds,
        "slow_threshold_ms": slow_threshold_ms,
    }


class ServiceAPITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "monitor.db"

    @asynccontextmanager
    async def client(self, status=200):
        transport = httpx.MockTransport(lambda _request: httpx.Response(status))
        app = create_app(self.path, transport)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            yield client

    async def wait_for_check(self, client, service_id, matches):
        async with asyncio.timeout(2):
            while True:
                response = await client.get(f"/services/{service_id}/checks")
                self.assertEqual(response.status_code, 200)
                for row in response.json():
                    if matches(row):
                        return row
                await asyncio.sleep(0.01)

    async def test_defaults_swagger_and_active_url_conflicts(self):
        async with self.client() as client:
            self.assertEqual((await client.get("/docs")).status_code, 200)
            creation = await client.post("/services", json={"name": " Payment API ", "url": PAYMENT_URL})
            self.assertEqual(creation.status_code, 201)
            service = creation.json()
            self.assertEqual(service["name"], "Payment API")
            self.assertEqual(
                [service[key] for key in ("interval_seconds", "timeout_seconds", "slow_threshold_ms")],
                [60, 5, 1000],
            )
            self.assertEqual((await client.post("/services", json=settings())).status_code, 409)
            product = await client.post("/services", json=settings(PRODUCT_URL))
            self.assertEqual(product.status_code, 201)
            path = f"/services/{service['id']}"
            self.assertEqual((await client.put(path, json=settings(PRODUCT_URL))).status_code, 409)
            self.assertEqual((await client.get(path)).json()["url"], PAYMENT_URL)

    async def test_rejects_invalid_urls_and_settings(self):
        async with self.client() as client:
            for invalid_url in (
                "http://localhost:8001/payment/health", "http://127.0.0.1:8000/payment/health",
                "http://127.0.0.1:8001/control/payment/error", PAYMENT_URL + "?test=1",
                "https://127.0.0.1:8001/payment/health", "http://127.0.0.1:8001/other/health",
            ):
                with self.subTest(url=invalid_url):
                    self.assertEqual((await client.post("/services", json=settings(invalid_url))).status_code, 422)
            for invalid in (
                {"name": " "}, {"interval_seconds": 0}, {"interval_seconds": True},
                {"timeout_seconds": -1}, {"timeout_seconds": "5"}, {"slow_threshold_ms": 0},
                {"slow_threshold_ms": 5000}, {"unexpected": 1},
            ):
                with self.subTest(invalid=invalid):
                    response = await client.post("/services", json={**settings(), **invalid})
                    self.assertEqual(response.status_code, 422)
            self.assertEqual((await client.get("/services/999999999999999999999999")).status_code, 422)
            self.assertEqual((await client.get("/services")).json(), [])

    async def test_edits_apply_to_new_checks_and_deletion_preserves_history(self):
        async with self.client() as client:
            service_id = (await client.post("/services", json=settings())).json()["id"]
            path = f"/services/{service_id}"
            first = await self.wait_for_check(client, service_id, lambda row: row["result"] == "Normal")
            self.assertEqual(first["interval_seconds"], 5)
            changed = settings(interval_seconds=0.08, timeout_seconds=2, slow_threshold_ms=900)
            changed["name"] = "Payment API Updated"
            response = await client.put(path, json=changed)
            self.assertEqual(response.status_code, 200)
            self.assertEqual((await client.get(path)).json()["name"], changed["name"])
            updated = await self.wait_for_check(client, service_id, lambda row: row["interval_seconds"] == 0.08)
            self.assertEqual((updated["timeout_seconds"], updated["slow_threshold_ms"]), (2, 900))
            self.assertEqual((await client.delete(path)).status_code, 204)
            self.assertEqual((await client.get("/services")).json(), [])
            self.assertEqual((await client.get(path)).status_code, 404)
            history = (await client.get(f"{path}/checks")).json()
            self.assertIn(first, history)
            await asyncio.sleep(0.20)
            self.assertEqual((await client.get(f"{path}/checks")).json(), history)
        async with self.client() as client:
            self.assertEqual((await client.get(f"{path}/checks")).json(), history)
            replacement = await client.post("/services", json=settings())
            self.assertEqual(replacement.status_code, 201)
            self.assertNotEqual(replacement.json()["id"], service_id)

    async def test_restart_preserves_open_incident_and_flags_recovery_gap(self):
        async with self.client(500) as client:
            service_id = (await client.post("/services", json=settings())).json()["id"]
            failed = await self.wait_for_check(client, service_id, lambda row: row["result"] == "Unavailable")
            path = f"/services/{service_id}"
            self.assertIsNone((await client.get(f"{path}/incidents")).json()[0]["recovered_at"])
        async with self.client() as client:
            self.assertEqual((await client.get("/services")).json()[0]["id"], service_id)
            recovered = await self.wait_for_check(client, service_id, lambda row: row["result"] == "Normal")
            self.assertTrue(recovered["observation_gap"])
            incident, = (await client.get(f"{path}/incidents")).json()
            self.assertEqual(incident["opened_check_id"], failed["id"])
            self.assertEqual(incident["recovered_check_id"], recovered["id"])
            self.assertTrue(incident["uncertain"])
            metrics = (await client.get(f"{path}/metrics")).json()
            self.assertEqual((metrics["evaluated_checks"], metrics["failed_checks"]), (2, 1))
            self.assertEqual(metrics["observation_gap_count"], 1)
        with closing(sqlite3.connect(self.path)) as database:
            self.assertEqual(database.execute("SELECT kind FROM notifications ORDER BY id").fetchall(), [
                ("outage",), ("recovery",),
            ])

    async def test_demo_control_validation_and_original_healthy_response(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=demo_api), base_url="http://testserver") as client:
            for service in ("payment", "product"):
                response = await client.get(f"/{service}/health")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": "healthy"})
            self.assertEqual((await client.post("/control/unknown/normal")).status_code, 422)
            self.assertEqual((await client.post("/control/payment/unknown")).status_code, 422)


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.storage = Storage(Path(directory) / "schedule.db")
        self.addCleanup(self.storage.close)

    async def start_monitor(self, handler):
        client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=None, follow_redirects=False, trust_env=False,
        ))
        monitor = Monitor(self.storage, client)
        monitor.start()
        self.addAsyncCleanup(monitor.close)
        return monitor

    async def wait_until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.01)

    async def test_three_planned_starts_in_fifteen_seconds(self):
        async def healthy(_request):
            await asyncio.sleep(0.12)
            return httpx.Response(200)

        monitor = await self.start_monitor(healthy)
        service = self.storage.create_service(settings())
        monitor.set_service(service)
        first_slot = monitor.schedules[service.id].next_start
        await asyncio.sleep(first_slot + 15 - perf_counter())
        rows = self.storage.checks(service.id)
        start = datetime.fromisoformat(rows[0]["scheduled_at"])
        planned = [(datetime.fromisoformat(row["scheduled_at"]) - start).total_seconds() for row in rows]
        self.assertEqual(planned, [0, 5, 10])
        for row in rows:
            offset = datetime.fromisoformat(row["started_at"]) - datetime.fromisoformat(row["scheduled_at"])
            self.assertGreaterEqual(offset.total_seconds(), 0)
            self.assertLess(offset.total_seconds(), 0.75)
            self.assertEqual(row["result"], "Normal")

    async def test_two_services_run_independently_and_busy_slots_are_skipped(self):
        payment_started = asyncio.Event()
        release_payment = asyncio.Event()
        payment_in_flight = 0
        peak_payment_in_flight = 0

        async def handler(request):
            nonlocal payment_in_flight, peak_payment_in_flight
            if request.url.path == "/payment/health":
                payment_in_flight += 1
                peak_payment_in_flight = max(peak_payment_in_flight, payment_in_flight)
                payment_started.set()
                try:
                    await release_payment.wait()
                finally:
                    payment_in_flight -= 1
            return httpx.Response(200)

        monitor = await self.start_monitor(handler)
        payment = self.storage.create_service(settings(interval_seconds=0.07))
        product = self.storage.create_service(settings(PRODUCT_URL, interval_seconds=0.07))
        monitor.set_service(payment)
        monitor.set_service(product)
        await self.wait_until(payment_started.is_set)
        await self.wait_until(lambda: len(self.storage.checks(product.id)) >= 3)
        payment_rows = self.storage.checks(payment.id)
        self.assertGreaterEqual(len(payment_rows), 2)
        self.assertTrue(all(row["result"] == "Skipped" and row["started_at"] is None for row in payment_rows))
        self.assertTrue(all(row["result"] == "Normal" for row in self.storage.checks(product.id)))

        release_payment.set()
        await self.wait_until(lambda: self.storage.metrics(payment)["successful_checks"] >= 1)
        self.assertEqual(peak_payment_in_flight, 1)
        result = self.storage.metrics(payment)
        self.assertEqual(result["estimated_uptime_percent"], 100)
        self.assertGreaterEqual(result["skipped_checks"], 2)

    async def test_timeout_includes_body_and_retains_available_status(self):
        class DelayedBody(httpx.AsyncByteStream):
            async def __aiter__(self):
                await asyncio.sleep(1)
                yield b"healthy"

        monitor = await self.start_monitor(lambda _request: httpx.Response(200, stream=DelayedBody()))
        service = self.storage.create_service(settings(timeout_seconds=0.10, slow_threshold_ms=50))
        monitor.set_service(service)
        await self.wait_until(lambda: self.storage.checks(service.id))
        check, = self.storage.checks(service.id)
        self.assertEqual((check["http_status"], check["result"], check["error_type"]), (200, "Unavailable", "timeout"))
        self.assertIsNone(self.storage.metrics(service)["average_successful_latency_ms"])

    async def test_connection_failure_and_redirect_are_distinct(self):
        requests = []

        def handler(request):
            requests.append(str(request.url))
            if str(request.url) == PAYMENT_URL:
                raise httpx.ConnectError("Connection refused.", request=request)
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8001/control/payment/error"})

        monitor = await self.start_monitor(handler)
        payment = self.storage.create_service(settings())
        product = self.storage.create_service(settings(PRODUCT_URL))
        monitor.set_service(payment)
        monitor.set_service(product)
        await self.wait_until(lambda: self.storage.checks(payment.id) and self.storage.checks(product.id))
        self.assertCountEqual(requests, [PAYMENT_URL, PRODUCT_URL])
        self.assertEqual(self.storage.checks(payment.id)[0]["error_type"], "connection_failure")
        self.assertEqual(self.storage.checks(product.id)[0]["error_type"], "http_error")

    async def test_clock_gap_discards_interrupted_check_without_failure(self):
        first_started = asyncio.Event()
        requests = 0

        async def handler(_request):
            nonlocal requests
            requests += 1
            if requests == 1:
                first_started.set()
                await asyncio.sleep(1)
            return httpx.Response(200)

        monitor = await self.start_monitor(handler)
        service = self.storage.create_service(settings())
        monitor.set_service(service)
        await self.wait_until(first_started.is_set)
        previous, previous_wall = monitor.clock_sample
        monitor.clock_sample = previous - CLOCK_GAP_SECONDS - 1, previous_wall
        monitor.changed.set()
        await self.wait_until(lambda: self.storage.checks(service.id))
        check, = self.storage.checks(service.id)
        self.assertTrue(check["observation_gap"])
        self.assertEqual(check["result"], "Normal")
        self.assertEqual(self.storage.incidents(service.id), [])
