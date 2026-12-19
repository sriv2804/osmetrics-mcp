"""Loads the synthetic dataset from CSV and exposes it as in-memory series."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from .generate import DATA_DIR, HOST_FILE, PROC_FILE
from .timeparse import TimeContext

STEP = timedelta(minutes=1)


@dataclass(frozen=True)
class MetricInfo:
    name: str
    unit: str
    description: str


METRICS: dict[str, MetricInfo] = {
    m.name: m
    for m in (
        MetricInfo("cpu_util_pct", "%", "Host CPU utilisation across all cores (0-100)."),
        MetricInfo("mem_used_pct", "%", "Host memory in use (0-100)."),
        MetricInfo("load_avg_1m", "runnable tasks", "1-minute load average (8-core host)."),
        MetricInfo("disk_io_mbps", "MB/s", "Disk read+write throughput."),
        MetricInfo("net_mbps", "Mbit/s", "Network throughput, in+out."),
        MetricInfo("api_latency_ms", "ms", "p95 request latency of the api_server process (a service-health proxy)."),
    )
}

PROCESS_FIELDS = {
    "pid": "process id",
    "name": "process name",
    "cpu_pct": "share of total host CPU, % (0-100)",
    "mem_pct": "share of host memory, % (0-100)",
}


@dataclass(frozen=True)
class ProcSample:
    pid: int
    name: str
    cpu_pct: float
    mem_pct: float


@dataclass
class Dataset:
    """One host, one sample per minute. Index ``i`` is minute ``start + i``."""

    start: datetime
    timestamps: list[datetime]
    series: dict[str, list[float]]
    processes: list[list[ProcSample]] = field(repr=False)

    @property
    def end(self) -> datetime:
        """Exclusive end of the data (last sample + 1 step). This is the reference time, 'now'."""
        return self.timestamps[-1] + STEP

    @property
    def reference_time(self) -> datetime:
        return self.end

    @property
    def time_context(self) -> TimeContext:
        day_start = self.start.replace(hour=0, minute=0, second=0, microsecond=0)
        return TimeContext(reference=self.reference_time, day_start=day_start)

    def __len__(self) -> int:
        return len(self.timestamps)

    def index_of(self, ts: datetime) -> int:
        """Index of the sample covering ``ts`` (floor to the minute)."""
        return int((ts - self.start) // STEP)


def load(data_dir: Path = DATA_DIR) -> Dataset:
    timestamps: list[datetime] = []
    series: dict[str, list[float]] = {name: [] for name in METRICS}
    with open(data_dir / HOST_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            timestamps.append(datetime.fromisoformat(row["ts"].replace("Z", "+00:00")))
            for name in METRICS:
                series[name].append(float(row[name]))

    if not timestamps:
        raise RuntimeError(f"dataset in {data_dir} is empty")
    start = timestamps[0]
    processes: list[list[ProcSample]] = [[] for _ in timestamps]
    with open(data_dir / PROC_FILE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ts = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
            idx = int((ts - start) // STEP)
            processes[idx].append(
                ProcSample(int(row["pid"]), row["name"], float(row["cpu_pct"]), float(row["mem_pct"]))
            )
    return Dataset(start=start, timestamps=timestamps, series=series, processes=processes)


@lru_cache(maxsize=1)
def default_dataset() -> Dataset:
    return load()
