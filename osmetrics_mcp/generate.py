"""Seeded generator for the synthetic 24-hour OS metrics dataset.

Run ``python -m osmetrics_mcp.generate`` to (re)write the CSV files in
``osmetrics_mcp/data/``. The output is fully determined by ``SEED``, so
re-running it produces byte-identical files.

The dataset is synthetic. It models one host with 8 cores, sampled once a
minute for 24 hours (UTC), with one planted incident: from 02:50 to 03:20
the ``backup_compress`` process drives host CPU above 90%, load climbs,
and ``api_server`` is starved (its CPU share drops and its latency rises).
"""

from __future__ import annotations

import csv
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEED = 20260114
DATA_DIR = Path(__file__).parent / "data"
HOST_FILE = "host_metrics.csv"
PROC_FILE = "process_samples.csv"

DATASET_START = datetime(2026, 1, 14, 0, 0, tzinfo=timezone.utc)
MINUTES = 24 * 60
INCIDENT_START_MIN = 2 * 60 + 50  # 02:50
INCIDENT_END_MIN = 3 * 60 + 20  # 03:20 (exclusive)

HOST_COLUMNS = [
    "ts",
    "cpu_util_pct",
    "mem_used_pct",
    "load_avg_1m",
    "disk_io_mbps",
    "net_mbps",
    "api_latency_ms",
]
PROC_COLUMNS = ["ts", "pid", "name", "cpu_pct", "mem_pct"]

# name -> (pid, baseline cpu %, cpu noise, baseline mem %)
PROCESSES: dict[str, tuple[int, float, float, float]] = {
    "api_server": (1201, 9.0, 1.5, 12.0),
    "postgres": (982, 6.0, 1.2, 18.0),
    "nginx": (744, 2.5, 0.6, 1.5),
    "redis": (811, 1.5, 0.4, 4.0),
    "worker_queue": (1340, 3.0, 1.0, 6.0),
    "log_shipper": (655, 1.2, 0.3, 2.0),
    "metrics_agent": (612, 0.8, 0.2, 1.0),
    "node_exporter": (598, 0.4, 0.1, 0.5),
    "cache_warmer": (1422, 1.0, 0.5, 3.0),
    "scheduler": (1105, 0.6, 0.2, 1.2),
    "cron": (402, 0.1, 0.05, 0.2),
    "sshd": (377, 0.1, 0.05, 0.3),
    "systemd": (1, 0.3, 0.1, 0.4),
    "kworker": (88, 0.5, 0.2, 0.0),
    "backup_compress": (2210, 0.2, 0.1, 0.8),
}


def _ts(minute: int) -> str:
    return (DATASET_START + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _diurnal(minute: int) -> float:
    """0..1 traffic curve: quiet at night, busy mid-afternoon (UTC)."""
    hours = minute / 60.0
    return 0.5 - 0.5 * math.cos(2 * math.pi * (hours - 3.0) / 24.0)


def _incident_intensity(minute: int) -> float:
    """0 outside the incident; ramps to 1 within 2 minutes, holds, then stops."""
    if not (INCIDENT_START_MIN <= minute < INCIDENT_END_MIN):
        return 0.0
    into = minute - INCIDENT_START_MIN
    return min(1.0, 0.85 + 0.075 * into)


def generate(seed: int = SEED) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    host_rows: list[dict] = []
    proc_rows: list[dict] = []
    load = 1.6

    for m in range(MINUTES):
        traffic = _diurnal(m)
        hog = _incident_intensity(m)
        procs: dict[str, tuple[float, float]] = {}

        for name, (_pid, base_cpu, noise, base_mem) in PROCESSES.items():
            if name == "backup_compress":
                cpu = base_cpu + abs(rng.gauss(0, noise))
            else:
                # Traffic-driven services scale with the diurnal curve.
                scale = 0.6 + 0.8 * traffic if name in {"api_server", "nginx", "postgres", "worker_queue"} else 1.0
                cpu = max(0.0, base_cpu * scale + rng.gauss(0, noise))
            mem = max(0.0, base_mem + rng.gauss(0, 0.15))
            procs[name] = (cpu, mem)

        if hog > 0:
            # backup_compress takes most of the machine and starves the API.
            others = sum(c for n, (c, _) in procs.items() if n not in {"backup_compress", "api_server"})
            api_cpu = procs["api_server"][0] * (1 - 0.7 * hog)
            procs["api_server"] = (api_cpu, procs["api_server"][1])
            target_total = 89.0 + 3.0 * hog + rng.uniform(0, 1.5)
            bc_cpu = max(60.0, target_total - others - api_cpu)
            procs["backup_compress"] = (bc_cpu, 3.5 + 2.0 * hog)

        cpu_total = min(99.5, sum(c for c, _ in procs.values()) + rng.uniform(1.0, 3.0))
        mem_used = min(95.0, 58.0 + 4.0 * traffic + 6.0 * hog + rng.gauss(0, 0.6))
        # Load follows runnable demand with an exponential decay (8 cores).
        demand = cpu_total / 100.0 * 8.0 + (6.0 * hog)
        load = load + (demand - load) * 0.25 + rng.gauss(0, 0.05)
        disk = max(0.5, 12.0 + 10.0 * traffic + rng.gauss(0, 2.0) + 140.0 * hog)
        net = max(1.0, 40.0 + 120.0 * traffic + rng.gauss(0, 8.0))
        latency = max(5.0, 38.0 + 10.0 * traffic + rng.gauss(0, 3.0) + 420.0 * hog * hog)

        ts = _ts(m)
        host_rows.append(
            {
                "ts": ts,
                "cpu_util_pct": round(cpu_total, 2),
                "mem_used_pct": round(mem_used, 2),
                "load_avg_1m": round(max(0.0, load), 2),
                "disk_io_mbps": round(disk, 2),
                "net_mbps": round(net, 2),
                "api_latency_ms": round(latency, 1),
            }
        )
        for name, (cpu, mem) in procs.items():
            proc_rows.append(
                {
                    "ts": ts,
                    "pid": PROCESSES[name][0],
                    "name": name,
                    "cpu_pct": round(cpu, 2),
                    "mem_pct": round(mem, 2),
                }
            )
    return host_rows, proc_rows


def write(out_dir: Path = DATA_DIR, seed: int = SEED) -> None:
    host_rows, proc_rows = generate(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    for filename, columns, rows in (
        (HOST_FILE, HOST_COLUMNS, host_rows),
        (PROC_FILE, PROC_COLUMNS, proc_rows),
    ):
        with open(out_dir / filename, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    write()
    print(f"wrote {HOST_FILE} and {PROC_FILE} to {DATA_DIR}")
