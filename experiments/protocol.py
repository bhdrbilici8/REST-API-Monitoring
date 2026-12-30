"""Stage 7 schedule and I/O shared by the runner and analysis."""

import csv
import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "raw"
RESULTS = ROOT / "results"
HOST = "127.0.0.1"
PORT = 8001
TIMEOUT = 5
THRESHOLD = 1000
DELAYS = {"normal": 0.120, "slow": 2.5, "error": 0.350, "timeout": 7.0}
PAYMENT = "/payment/health"


@dataclass(frozen=True)
class Window:
    name: str
    start: int
    end: int
    mode: str


@dataclass(frozen=True)
class Trial:
    key: str
    group: str
    interval: int
    duration: int
    paths: tuple[str, ...] = (PAYMENT,)
    windows: tuple[Window, ...] = ()

    @property
    def slots(self):
        return self.duration // self.interval * len(self.paths)

    def window_at(self, elapsed, path):
        if path == PAYMENT:
            return next((w for w in self.windows if w.start <= elapsed < w.end), None)


ROUND_A = (
    Window("Slow response", 12, 34, "slow"),
    Window("Short outage", 56, 66, "error"),
    Window("Longer outage", 92, 157, "error"),
    Window("Timeout condition", 189, 206, "timeout"),
)
ROUND_B = tuple(Window(w.name, w.start + 20, w.end + 20, w.mode) for w in ROUND_A)
PILOT = Trial("pilot", "pilot", 5, 120, windows=ROUND_A[:2])
INTERVALS = tuple(
    Trial(f"{group}{interval:02}", group, interval, 240, windows=windows)
    for group, order, windows in (("A", (5, 15, 30, 60), ROUND_A),
                                  ("B", (60, 30, 15, 5), ROUND_B))
    for interval in order
)
CAPACITY = tuple(
    Trial(f"capacity{count:02}", "capacity", 5, 60,
          tuple(f"/capacity/{n:02}/health" for n in range(1, count + 1)))
    for count in (1, 5, 10, 20)
)
PHONE = tuple(
    Trial(f"phone{n}", "phone", 5, 40, windows=(Window("Phone outage", 12, 25, "error"),))
    for n in range(1, 4)
)


def write_csv(path, rows, fields=None):
    if fields is None:
        fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
