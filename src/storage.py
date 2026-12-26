import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .metrics import SUCCESSFUL_RESULTS, estimate_incident_duration, summarize_measurements, uptime

SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    interval_seconds REAL NOT NULL,
    timeout_seconds REAL NOT NULL,
    slow_threshold_ms REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    observation_gap_pending INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS active_service_urls ON services(url) WHERE active = 1;

CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services(id),
    scheduled_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    http_status INTEGER,
    elapsed_ms REAL,
    result TEXT NOT NULL,
    error_type TEXT,
    url TEXT NOT NULL,
    interval_seconds REAL NOT NULL,
    timeout_seconds REAL NOT NULL,
    slow_threshold_ms REAL NOT NULL,
    observation_gap INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS service_checks ON checks(service_id, id);
CREATE INDEX IF NOT EXISTS check_times ON checks(service_id, COALESCE(started_at, scheduled_at));

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services(id),
    opened_check_id INTEGER NOT NULL REFERENCES checks(id),
    recovered_check_id INTEGER REFERENCES checks(id),
    started_at TEXT NOT NULL,
    recovered_at TEXT,
    estimated_duration_ms REAL,
    uncertain INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS service_incidents ON incidents(service_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS open_service_incidents
    ON incidents(service_id) WHERE recovered_at IS NULL;

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    service_id INTEGER NOT NULL REFERENCES services(id),
    check_id INTEGER NOT NULL UNIQUE REFERENCES checks(id),
    incident_id INTEGER REFERENCES incidents(id),
    kind TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    is_slow INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class Service:
    id: int
    name: str
    url: str
    interval_seconds: float
    timeout_seconds: float
    slow_threshold_ms: float
    active: bool
    observation_gap_pending: bool


@dataclass(frozen=True)
class Check:
    scheduled_at: str
    result: str
    started_at: str | None = None
    finished_at: str | None = None
    http_status: int | None = None
    elapsed_ms: float | None = None
    error_type: str | None = None


class DuplicateServiceURL(Exception):
    pass


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        try:
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.executescript(SCHEMA)
            self._upgrade_notifications()
        except Exception:
            self.connection.close()
            raise

    def _upgrade_notifications(self) -> None:
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(notifications)")}
        additions = {
            "delivery_outcome": "TEXT NOT NULL DEFAULT 'unattempted'",
            "telegram_responded_at": "TEXT",
            "delivery_elapsed_ms": "REAL",
            "failure_reason": "TEXT",
        }
        with self.connection:
            for name, definition in additions.items():
                if name not in columns:
                    self.connection.execute(f"ALTER TABLE notifications ADD COLUMN {name} {definition}")

    def close(self) -> None:
        self.connection.close()

    @staticmethod
    def _service(row: sqlite3.Row) -> Service:
        values = dict(row)
        values["active"] = bool(values["active"])
        values["observation_gap_pending"] = bool(values["observation_gap_pending"])
        return Service(**values)

    def active_services(self) -> list[Service]:
        rows = self.connection.execute("SELECT * FROM services WHERE active = 1 ORDER BY id")
        return [self._service(row) for row in rows]

    def get_service(self, service_id: int) -> Service | None:
        row = self.connection.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
        return self._service(row) if row is not None else None

    def create_service(self, settings: dict) -> Service:
        try:
            with self.connection:
                row = self.connection.execute(
                    """INSERT INTO services (name, url, interval_seconds, timeout_seconds, slow_threshold_ms)
                       VALUES (:name, :url, :interval_seconds, :timeout_seconds, :slow_threshold_ms)
                       RETURNING *""",
                    settings,
                ).fetchone()
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                raise DuplicateServiceURL from error
            raise
        return self._service(row)

    def update_service(self, service_id: int, settings: dict) -> Service | None:
        try:
            with self.connection:
                row = self.connection.execute(
                    """UPDATE services
                       SET name = :name, url = :url, interval_seconds = :interval_seconds,
                           timeout_seconds = :timeout_seconds, slow_threshold_ms = :slow_threshold_ms
                       WHERE id = :id AND active = 1 RETURNING *""",
                    {**settings, "id": service_id},
                ).fetchone()
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                raise DuplicateServiceURL from error
            raise
        return self._service(row) if row is not None else None

    def deactivate_service(self, service_id: int) -> bool:
        with self.connection:
            updated = self.connection.execute(
                "UPDATE services SET active = 0 WHERE id = ? AND active = 1", (service_id,)
            )
        return updated.rowcount == 1

    def mark_observation_gap(self, service_id: int | None = None) -> None:
        with self.connection:
            self.connection.execute(
                """UPDATE services SET observation_gap_pending = 1
                   WHERE active = 1 AND (? IS NULL OR id = ?)""",
                (service_id, service_id),
            )
            self.connection.execute(
                """UPDATE incidents SET uncertain = 1 WHERE recovered_at IS NULL
                   AND service_id IN (SELECT id FROM services WHERE active = 1 AND (? IS NULL OR id = ?))""",
                (service_id, service_id),
            )

    def record_check(self, service: Service, check: Check) -> int | None:
        with self.connection:
            stored_service = self.get_service(service.id)
            if stored_service is None or not stored_service.active:
                return
            evaluated = check.result != "Skipped"
            gap = evaluated and stored_service.observation_gap_pending
            previous = None
            if evaluated:
                previous = self.connection.execute(
                    """SELECT result FROM checks WHERE service_id = ? AND result != 'Skipped'
                       ORDER BY id DESC LIMIT 1""",
                    (service.id,),
                ).fetchone()
            check_id = self.connection.execute(
                """INSERT INTO checks (service_id, scheduled_at, started_at, finished_at, http_status,
                                       elapsed_ms, result, error_type, url, interval_seconds,
                                       timeout_seconds, slow_threshold_ms, observation_gap)
                   VALUES (:id, :scheduled_at, :started_at, :finished_at, :http_status,
                           :elapsed_ms, :result, :error_type, :url, :interval_seconds,
                           :timeout_seconds, :slow_threshold_ms, :observation_gap)""",
                {**asdict(service), **asdict(check), "observation_gap": gap},
            ).lastrowid
            if gap:
                self.connection.execute(
                    "UPDATE services SET observation_gap_pending = 0 WHERE id = ?", (service.id,)
                )
            if evaluated:
                return self._record_transition(service.id, check_id, check, previous, gap)

    def _record_transition(
        self, service_id: int, check_id: int, check: Check, previous: sqlite3.Row | None, gap: bool
    ) -> int | None:
        open_incident = self.connection.execute(
            "SELECT * FROM incidents WHERE service_id = ? AND recovered_at IS NULL", (service_id,)
        ).fetchone()
        incident_id = open_incident["id"] if open_incident is not None else None

        if check.result not in SUCCESSFUL_RESULTS:
            if open_incident is not None:
                return
            incident_id = self.connection.execute(
                """INSERT INTO incidents (service_id, opened_check_id, started_at, uncertain)
                   VALUES (?, ?, ?, ?)""",
                (service_id, check_id, check.started_at, gap),
            ).lastrowid
            kind = "outage"
        elif open_incident is not None:
            duration = estimate_incident_duration(open_incident["started_at"], check.started_at)
            uncertain = bool(open_incident["uncertain"] or gap or duration is None)
            self.connection.execute(
                """UPDATE incidents SET recovered_check_id = ?, recovered_at = ?,
                       estimated_duration_ms = ?, uncertain = ? WHERE id = ?""",
                (check_id, check.started_at, duration, uncertain, incident_id),
            )
            kind = "recovery"
        elif check.result == "Slow" and (previous is None or previous["result"] != "Slow"):
            kind = "slow"
        else:
            return

        return self.connection.execute(
            """INSERT INTO notifications (service_id, check_id, incident_id, kind, decided_at, is_slow)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (service_id, check_id, incident_id, kind, datetime.now(UTC).isoformat(), check.result == "Slow"),
        ).lastrowid

    def notification(self, notification_id: int) -> sqlite3.Row:
        return self.connection.execute(
            """SELECT n.kind, n.is_slow, c.elapsed_ms, c.slow_threshold_ms, c.http_status,
                      c.error_type, c.timeout_seconds, i.estimated_duration_ms, i.uncertain
               FROM notifications n JOIN checks c ON c.id = n.check_id
               LEFT JOIN incidents i ON i.id = n.incident_id WHERE n.id = ?""",
            (notification_id,),
        ).fetchone()

    def record_delivery(
        self, notification_id: int, outcome: str, responded_at: str | None = None,
        elapsed_ms: float | None = None, reason: str | None = None,
    ) -> None:
        with self.connection:
            self.connection.execute(
                """UPDATE notifications SET delivery_outcome = ?, telegram_responded_at = ?,
                          delivery_elapsed_ms = ?, failure_reason = ? WHERE id = ?""",
                (outcome, responded_at, elapsed_ms, reason, notification_id),
            )

    def checks(self, service_id: int) -> list[dict]:
        rows = self.connection.execute(
            "SELECT * FROM checks WHERE service_id = ? ORDER BY scheduled_at, id", (service_id,)
        )
        return [{**dict(row), "observation_gap": bool(row["observation_gap"])} for row in rows]

    def incidents(self, service_id: int) -> list[dict]:
        rows = self.connection.execute("SELECT * FROM incidents WHERE service_id = ? ORDER BY id", (service_id,))
        return [{**dict(row), "uncertain": bool(row["uncertain"])} for row in rows]

    def metrics(self, service: Service) -> dict:
        checks = self.connection.execute(
            "SELECT result, elapsed_ms, observation_gap FROM checks WHERE service_id = ? ORDER BY id", (service.id,)
        )
        incidents = self.connection.execute(
            "SELECT estimated_duration_ms FROM incidents WHERE service_id = ?", (service.id,)
        )
        return summarize_measurements(checks, incidents, service.observation_gap_pending)

    def dashboard_service(self, service: Service, now: datetime, *, detail: bool = False) -> dict:
        end = now.astimezone(UTC)
        week = end - timedelta(days=7)
        day = end - timedelta(hours=24)
        params = {
            "id": service.id, "end": end.isoformat(timespec="microseconds"),
            "week": week.isoformat(), "day": day.isoformat(),
            "week_exclusive": week.isoformat(timespec="microseconds"),
        }
        latest = self.connection.execute(
            """SELECT result, started_at, elapsed_ms, http_status, error_type, timeout_seconds
               FROM checks WHERE service_id = :id AND started_at <= :end AND result != 'Skipped'
               ORDER BY id DESC LIMIT 1""", params,
        ).fetchone()
        stats = dict(self.connection.execute(
            """SELECT COUNT(*) FILTER (WHERE result != 'Skipped') AS evaluated_checks,
                      COUNT(*) FILTER (WHERE result IN ('Slow','Normal')) AS successful_checks,
                      COUNT(*) FILTER (WHERE result = 'Skipped') AS skipped_checks,
                      MIN(started_at) AS observed_from, MAX(finished_at) AS observed_to,
                      MIN(interval_seconds) AS min_interval, MAX(interval_seconds) AS max_interval,
                      COUNT(*) FILTER (WHERE observation_gap = 1) AS observation_gap_count
               FROM checks WHERE service_id = :id
               AND COALESCE(started_at, scheduled_at) BETWEEN :week AND :end""", params,
        ).fetchone())
        intervals = {stats.pop("min_interval"), stats.pop("max_interval"), service.interval_seconds}
        stats["interval_changed"] = len(intervals - {None}) > 1
        stats["estimated_uptime_percent"] = uptime(stats["successful_checks"], stats["evaluated_checks"])
        data = {
            **asdict(service), **stats, "latest": dict(latest) if latest else None,
            "status": latest["result"] if latest else "Pending",
        }
        if not detail:
            return data

        samples = self.connection.execute(
            """SELECT COALESCE(started_at, scheduled_at) AS time, result, elapsed_ms,
                      observation_gap, interval_seconds, http_status, error_type, timeout_seconds
               FROM checks WHERE service_id = :id
               AND COALESCE(started_at, scheduled_at) BETWEEN :day AND :end ORDER BY time, id""",
            params,
        )
        chart = []
        for row in samples:
            point = dict(row)
            if row["result"] not in SUCCESSFUL_RESULTS:
                point["elapsed_ms"] = None
            chart.append(point)
        latency = summarize_measurements(chart, [], service.observation_gap_pending)
        for key in ("min_successful_latency_ms", "average_successful_latency_ms", "max_successful_latency_ms"):
            data[key] = latency[key]
        data["chart"] = chart
        data["errors"] = [dict(row) for row in self.connection.execute(
            """SELECT started_at, http_status, error_type, elapsed_ms, timeout_seconds
               FROM checks WHERE service_id = :id AND result = 'Unavailable'
               AND started_at BETWEEN :week AND :end ORDER BY started_at DESC""", params,
        )]
        incidents = []
        for incident in self.connection.execute(
            """SELECT started_at, recovered_at, uncertain FROM incidents WHERE service_id = :id
               AND started_at <= :end AND (recovered_at IS NULL OR recovered_at > :week_exclusive)
               ORDER BY started_at DESC""", params,
        ):
            start = max(week, datetime.fromisoformat(incident["started_at"]))
            recovered = incident["recovered_at"]
            duration = None
            if recovered:
                stop = min(end, datetime.fromisoformat(recovered))
                duration = estimate_incident_duration(start.isoformat(), stop.isoformat())
            incidents.append({
                **dict(incident), "uncertain": bool(incident["uncertain"]),
                "window_duration_ms": duration,
            })
        data["incidents"] = incidents
        data["incident_count"] = len(incidents)
        data["open_incidents"] = sum(i["recovered_at"] is None for i in incidents)
        durations = [i["window_duration_ms"] for i in incidents if i["window_duration_ms"] is not None]
        data["closed_incident_duration_ms"] = sum(durations) if durations or stats["evaluated_checks"] else None
        return data
