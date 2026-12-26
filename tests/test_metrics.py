import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from src.metrics import classify_check
from src.storage import Check, Storage


class MetricsTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.storage = Storage(Path(directory) / "metrics.db")
        self.addCleanup(self.storage.close)
        self.service = self.storage.create_service({
            "name": "Payment API",
            "url": "http://127.0.0.1:8001/payment/health",
            "interval_seconds": 5,
            "timeout_seconds": 5,
            "slow_threshold_ms": 1000,
        })
        self.start = datetime(2026, 1, 1, tzinfo=UTC)

    def record(self, offset, http_status, elapsed_ms, error_type=None):
        started = self.start + timedelta(seconds=offset)
        result, error = classify_check(http_status, elapsed_ms, 1000, error_type)
        self.storage.record_check(
            self.service,
            Check(
                scheduled_at=started.isoformat(),
                result=result,
                started_at=started.isoformat(),
                finished_at=(started + timedelta(milliseconds=elapsed_ms)).isoformat(),
                http_status=http_status,
                elapsed_ms=elapsed_ms,
                error_type=error,
            ),
        )

    def decisions(self):
        return self.storage.connection.execute(
            "SELECT kind, is_slow FROM notifications WHERE service_id = ? ORDER BY id",
            (self.service.id,),
        ).fetchall()

    def test_five_check_sequence(self):
        self.record(0, 200, 120)
        self.record(5, 200, 2500)
        self.record(10, 500, 350)
        self.record(15, None, 5000, "timeout")
        self.record(20, 200, 145)

        rows = self.storage.checks(self.service.id)
        self.assertEqual([row["result"] for row in rows], ["Normal", "Slow", "Unavailable", "Unavailable", "Normal"])
        self.assertEqual([row["error_type"] for row in rows], [None, None, "http_error", "timeout", None])
        result = self.storage.metrics(self.service)
        for key, expected in {
            "evaluated_checks": 5,
            "successful_checks": 3,
            "failed_checks": 2,
            "skipped_checks": 0,
            "estimated_uptime_percent": 60.0,
            "incident_count": 1,
            "closed_incident_duration_ms": 10000.0,
            "min_successful_latency_ms": 120.0,
            "max_successful_latency_ms": 2500.0,
            "status": "Normal",
        }.items():
            with self.subTest(key=key):
                self.assertEqual(result[key], expected)
        self.assertAlmostEqual(result["average_successful_latency_ms"], 921.6666667, places=6)
        self.assertEqual([tuple(row) for row in self.decisions()], [("slow", 1), ("outage", 0), ("recovery", 0)])
        incident, = self.storage.incidents(self.service.id)
        self.assertEqual(incident["opened_check_id"], rows[2]["id"])
        self.assertEqual(incident["recovered_check_id"], rows[4]["id"])
        self.assertFalse(incident["uncertain"])

    def test_threshold_and_success_status_codes(self):
        self.assertEqual(classify_check(200, 1000, 1000), ("Normal", None))
        self.assertEqual(classify_check(204, 1000.001, 1000), ("Slow", None))
        self.assertEqual(classify_check(302, 20, 1000), ("Unavailable", "http_error"))

    def test_slow_recovery_records_only_one_decision(self):
        self.record(0, None, 25, "connection_failure")
        self.record(5, 200, 2500)
        self.record(10, 200, 2500)
        self.assertEqual([tuple(row) for row in self.decisions()], [("outage", 0), ("recovery", 1)])
        result = self.storage.metrics(self.service)
        self.assertEqual(result["status"], "Slow")
        self.assertEqual(result["closed_incident_duration_ms"], 5000)

    def test_empty_history_and_skips_have_no_evaluated_data(self):
        self.assertEqual(self.storage.checks(self.service.id), [])
        empty = self.storage.metrics(self.service)
        self.assertEqual((empty["status"], empty["measurement_status"], empty["evaluated_checks"]), ("Pending", "No data", 0))
        self.storage.record_check(self.service, Check(self.start.isoformat(), "Skipped"))
        result = self.storage.metrics(self.service)
        self.assertEqual(result["status"], "Pending")
        self.assertEqual(result["measurement_status"], "No data")
        self.assertEqual(result["evaluated_checks"], 0)
        self.assertEqual(result["skipped_checks"], 1)
        for key in (
            "estimated_uptime_percent", "min_successful_latency_ms", "average_successful_latency_ms",
            "max_successful_latency_ms", "closed_incident_duration_ms",
        ):
            self.assertIsNone(result[key])
        self.assertEqual(self.decisions(), [])
