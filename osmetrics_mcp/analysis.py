"""Pure query logic behind the MCP tools and resources.

Every function returns a JSON-ready dict. Inputs the caller (a model) can fix,
such as an unknown metric or a bad time range, raise ``ToolInputError`` with a
message that says what to do instead. The server turns those into tool results
with ``isError: true``. Anything else is a real fault and propagates.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from statistics import fmean

from .data import METRICS, PROCESS_FIELDS, STEP, Dataset
from .timeparse import (
    TimeParseError,
    fmt,
    fmt_duration,
    is_range,
    parse_duration,
    parse_instant,
    parse_range,
)

MAX_POINTS = 300
MAX_TOP_N = 15
AGGS = ("avg", "max", "min", "p95")
SORT_KEYS = ("cpu", "mem")
# Steps the server may widen to when a query would exceed MAX_POINTS, in minutes.
_NICE_STEPS_MIN = (1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440)
CPU_HOG_METRIC = "cpu_util_pct"


class ToolInputError(ValueError):
    """An input the model can correct. The message is shown to the model."""


# --------------------------------------------------------------------------- helpers


def _r(x: float) -> float:
    return round(x, 2)


def _metric(name: str) -> str:
    if name not in METRICS:
        raise ToolInputError(f"unknown metric '{name}'; available: {list(METRICS)}")
    return name


def _clamp(ds: Dataset, start: datetime, end: datetime, label: str) -> tuple[int, int, list[str]]:
    """Map [start, end) to sample indices, clamping to the data. Returns (i0, i1, notes)."""
    notes: list[str] = []
    if end <= ds.start or start >= ds.end:
        raise ToolInputError(
            f"{label} {fmt(start)} .. {fmt(end)} has no data; the dataset covers "
            f"{fmt(ds.start)} .. {fmt(ds.end)} (reference time 'now' = {fmt(ds.reference_time)})"
        )
    if start < ds.start or end > ds.end:
        notes.append(f"{label} clamped to the dataset ({fmt(ds.start)} .. {fmt(ds.end)})")
    start, end = max(start, ds.start), min(end, ds.end)
    i0 = ds.index_of(start)
    i1 = math.ceil((end - ds.start) / STEP)
    if i1 <= i0:
        raise ToolInputError(f"{label} {fmt(start)} .. {fmt(end)} is shorter than one sample (1m)")
    return i0, i1, notes


def _range(ds: Dataset, text: str, label: str) -> tuple[int, int, list[str]]:
    try:
        start, end = parse_range(text, ds.time_context)
    except TimeParseError as e:
        raise ToolInputError(f"{label}: {e}") from None
    return _clamp(ds, start, end, label)


def _instant(ds: Dataset, text: str, label: str) -> datetime:
    try:
        return parse_instant(text, ds.time_context)
    except TimeParseError as e:
        raise ToolInputError(f"{label}: {e}") from None


def _duration(text: str, label: str) -> timedelta:
    try:
        return parse_duration(text)
    except TimeParseError as e:
        raise ToolInputError(f"{label}: {e}") from None


def _aggregate(values: list[float], agg: str) -> float:
    if agg == "avg":
        return fmean(values)
    if agg == "max":
        return max(values)
    if agg == "min":
        return min(values)
    # p95, nearest-rank
    ordered = sorted(values)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return ordered[rank - 1]


def _window_info(ds: Dataset, i0: int, i1: int) -> dict:
    return {"start": fmt(ds.timestamps[i0]), "end": fmt(ds.timestamps[i1 - 1] + STEP)}


# --------------------------------------------------------------------------- catalog


def catalog(ds: Dataset) -> dict:
    return {
        "host": "synthetic-host-01 (8 cores, synthetic data)",
        "resolution": "1m",
        "time_range": {"start": fmt(ds.start), "end": fmt(ds.end)},
        "reference_time": fmt(ds.reference_time),
        "timezone": "UTC",
        "time_rules": (
            "'now' and relative ranges such as 'last 1h' resolve against reference_time, never the wall clock. "
            "Ranges are half-open [start, end). Bare 'HH:MM' means that time on the dataset's day."
        ),
        "metrics": [{"name": m.name, "unit": m.unit, "description": m.description} for m in METRICS.values()],
        "process_samples": {
            "fields": PROCESS_FIELDS,
            "processes": sorted({p.name for p in ds.processes[0]}),
        },
        "limits": {"max_points_per_query": MAX_POINTS, "max_top_n": MAX_TOP_N},
    }


def list_metrics(ds: Dataset) -> dict:
    return {
        "metrics": [{"name": m.name, "unit": m.unit, "description": m.description} for m in METRICS.values()],
        "time_range": {"start": fmt(ds.start), "end": fmt(ds.end)},
        "reference_time": fmt(ds.reference_time),
        "resolution": "1m",
    }


# --------------------------------------------------------------------------- query_metric


def query_metric(ds: Dataset, name: str, start: str, end: str, agg: str = "avg", step: str = "5m") -> dict:
    _metric(name)
    if agg not in AGGS:
        raise ToolInputError(f"unknown agg '{agg}'; use one of {list(AGGS)}")
    t0, t1 = _instant(ds, start, "start"), _instant(ds, end, "end")
    if t1 <= t0:
        raise ToolInputError(f"end {fmt(t1)} must be after start {fmt(t0)}")
    i0, i1, notes = _clamp(ds, t0, t1, "range")

    step_td = _duration(step, "step")
    step_min = max(1, math.ceil(step_td.total_seconds() / 60))
    if step_td.total_seconds() < 60:
        notes.append("step raised to the data resolution, 1m")
    requested_step = step_min
    n_samples = i1 - i0
    if math.ceil(n_samples / step_min) > MAX_POINTS:
        needed = math.ceil(n_samples / MAX_POINTS)
        step_min = next((s for s in _NICE_STEPS_MIN if s >= needed), needed)
        notes.append(
            f"step increased from {fmt_duration(timedelta(minutes=requested_step))} to "
            f"{fmt_duration(timedelta(minutes=step_min))} to stay within {MAX_POINTS} points"
        )

    values = ds.series[name]
    points = []
    for b0 in range(i0, i1, step_min):
        b1 = min(b0 + step_min, i1)
        points.append({"ts": fmt(ds.timestamps[b0]), "value": _r(_aggregate(values[b0:b1], agg))})

    return {
        "metric": name,
        "unit": METRICS[name].unit,
        "agg": agg,
        "step": fmt_duration(timedelta(minutes=step_min)),
        "step_adjusted": step_min != requested_step,
        "window": _window_info(ds, i0, i1),
        "points": points,
        "notes": notes,
    }


# --------------------------------------------------------------------------- top_processes


def top_processes(ds: Dataset, at_or_range: str, n: int = 5, sort_by: str = "cpu") -> dict:
    if sort_by not in SORT_KEYS:
        raise ToolInputError(f"unknown sort_by '{sort_by}'; use one of {list(SORT_KEYS)}")
    if not 1 <= n <= MAX_TOP_N:
        raise ToolInputError(f"n must be between 1 and {MAX_TOP_N}; got {n}")

    notes: list[str] = []
    if is_range(at_or_range):
        i0, i1, notes = _range(ds, at_or_range, "at_or_range")
        mode = "range"
    else:
        ts = _instant(ds, at_or_range, "at_or_range")
        if ts == ds.end:
            ts = ds.end - STEP  # 'now' is the exclusive end; use the last sample.
            notes.append("'now' is the end of the data; using the last sample")
        if not ds.start <= ts < ds.end:
            raise ToolInputError(
                f"time {fmt(ts)} has no data; the dataset covers {fmt(ds.start)} .. {fmt(ds.end)}"
            )
        i0 = ds.index_of(ts)
        i1 = i0 + 1
        mode = "instant"

    acc: dict[str, dict] = {}
    for i in range(i0, i1):
        for p in ds.processes[i]:
            entry = acc.setdefault(p.name, {"pid": p.pid, "name": p.name, "cpu": [], "mem": []})
            entry["cpu"].append(p.cpu_pct)
            entry["mem"].append(p.mem_pct)

    rows = [
        {
            "pid": e["pid"],
            "name": e["name"],
            "cpu_pct": _r(fmean(e["cpu"])),
            "mem_pct": _r(fmean(e["mem"])),
            **({"cpu_pct_max": _r(max(e["cpu"]))} if mode == "range" else {}),
        }
        for e in acc.values()
    ]
    key = "cpu_pct" if sort_by == "cpu" else "mem_pct"
    rows.sort(key=lambda r: (-r[key], r["name"]))
    host_cpu = ds.series["cpu_util_pct"][i0:i1]
    return {
        "mode": mode,
        "window": _window_info(ds, i0, i1),
        "aggregation": "mean over the window" if mode == "range" else "single 1m sample",
        "sort_by": sort_by,
        "host_cpu_util_pct": _r(fmean(host_cpu)),
        "processes": rows[:n],
        "notes": notes,
    }


# --------------------------------------------------------------------------- detect_cpu_hog


def _episode(ds: Dataset, s: int, e: int, window: tuple[int, int], threshold: float) -> dict:
    cpu = ds.series["cpu_util_pct"]
    peak_i = max(range(s, e), key=lambda i: cpu[i])
    per_proc: dict[str, list[float]] = {}
    pids: dict[str, int] = {}
    for i in range(s, e):
        for p in ds.processes[i]:
            per_proc.setdefault(p.name, []).append(p.cpu_pct)
            pids[p.name] = p.pid
    means = sorted(((fmean(v), name) for name, v in per_proc.items()), reverse=True)
    host_mean = fmean(cpu[s:e])

    # Baseline: the 30 minutes before the episode (or what exists of it).
    base_samples: dict[str, list[float]] = {}
    for i in range(max(0, s - 30), s):
        for p in ds.processes[i]:
            base_samples.setdefault(p.name, []).append(p.cpu_pct)
    baseline = {name: fmean(v) for name, v in base_samples.items()}

    def proc_entry(mean: float, name: str) -> dict:
        entry = {
            "pid": pids[name],
            "name": name,
            "mean_cpu_pct": _r(mean),
            "share_of_host_cpu_pct": _r(100 * mean / host_mean) if host_mean else 0.0,
        }
        if name in baseline:
            entry["baseline_cpu_pct_30m_before"] = _r(baseline[name])
        return entry

    load = ds.series["load_avg_1m"][s:e]
    start_ts = ds.timestamps[s]
    return {
        "id": f"cpu-hog-{start_ts.strftime('%Y%m%dT%H%MZ')}",
        "start": fmt(start_ts),
        "end": fmt(ds.timestamps[e - 1] + STEP),
        "duration": fmt_duration((e - s) * STEP),
        "threshold_pct": threshold,
        "peak_cpu_util_pct": _r(cpu[peak_i]),
        "peak_at": fmt(ds.timestamps[peak_i]),
        "mean_cpu_util_pct": _r(host_mean),
        "peak_load_avg_1m": _r(max(load)),
        "responsible_process": proc_entry(*means[0]),
        "top_contributors": [proc_entry(m, n) for m, n in means[:3]],
        "truncated_by_window": s == window[0] or e == window[1],
    }


def detect_cpu_hog(
    ds: Dataset, window: str = "last 24h", threshold_pct: float = 85, min_duration: str = "5m"
) -> dict:
    if not 0 < threshold_pct <= 100:
        raise ToolInputError(f"threshold_pct must be in (0, 100]; got {threshold_pct}")
    i0, i1, notes = _range(ds, window, "window")
    min_samples = max(1, math.ceil(_duration(min_duration, "min_duration") / STEP))

    cpu = ds.series["cpu_util_pct"]
    episodes = []
    i = i0
    while i < i1:
        if cpu[i] >= threshold_pct:
            j = i
            while j < i1 and cpu[j] >= threshold_pct:
                j += 1
            if j - i >= min_samples:
                episodes.append(_episode(ds, i, j, (i0, i1), threshold_pct))
            i = j
        else:
            i += 1

    return {
        "window": _window_info(ds, i0, i1),
        "metric": CPU_HOG_METRIC,
        "rule": f"{CPU_HOG_METRIC} >= {threshold_pct}% for at least {fmt_duration(min_samples * STEP)}",
        "episode_count": len(episodes),
        "episodes": episodes,
        "notes": notes,
    }


def get_incident(ds: Dataset, incident_id: str) -> dict:
    found = detect_cpu_hog(ds, window=f"{fmt(ds.start)}/{fmt(ds.end)}")
    for ep in found["episodes"]:
        if ep["id"] == incident_id:
            return ep
    known = [ep["id"] for ep in found["episodes"]]
    raise ToolInputError(f"unknown incident '{incident_id}'; known incidents: {known}")


def list_incident_ids(ds: Dataset) -> list[str]:
    return [ep["id"] for ep in detect_cpu_hog(ds, window=f"{fmt(ds.start)}/{fmt(ds.end)}")["episodes"]]


# --------------------------------------------------------------------------- compare_windows


def compare_windows(ds: Dataset, metric: str, window_a: str, window_b: str) -> dict:
    _metric(metric)
    a0, a1, notes_a = _range(ds, window_a, "window_a")
    b0, b1, notes_b = _range(ds, window_b, "window_b")
    va, vb = ds.series[metric][a0:a1], ds.series[metric][b0:b1]
    mean_a, mean_b, max_a, max_b = fmean(va), fmean(vb), max(va), max(vb)

    def pct(a: float, b: float) -> float | None:
        return _r(100 * (b - a) / a) if a else None

    return {
        "metric": metric,
        "unit": METRICS[metric].unit,
        "window_a": {**_window_info(ds, a0, a1), "mean": _r(mean_a), "max": _r(max_a), "samples": len(va)},
        "window_b": {**_window_info(ds, b0, b1), "mean": _r(mean_b), "max": _r(max_b), "samples": len(vb)},
        "delta": {
            "mean": _r(mean_b - mean_a),
            "max": _r(max_b - max_a),
            "mean_pct_change": pct(mean_a, mean_b),
        },
        "notes": notes_a + notes_b,
    }
