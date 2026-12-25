"""Detector and query logic, tested without the protocol layer."""

import pytest

from osmetrics_mcp import analysis
from osmetrics_mcp.analysis import MAX_POINTS, ToolInputError

INCIDENT_ID = "cpu-hog-20260114T0250Z"


# ------------------------------------------------------------------ detector


def test_detector_finds_exactly_the_planted_episode(ds):
    out = analysis.detect_cpu_hog(ds, "last 24h")
    assert out["episode_count"] == 1
    ep = out["episodes"][0]
    assert ep["id"] == INCIDENT_ID
    assert ep["start"] == "2026-01-14T02:50:00Z"
    assert ep["end"] == "2026-01-14T03:20:00Z"
    assert ep["duration"] == "30m"
    assert ep["peak_cpu_util_pct"] > 90
    assert "02:50" <= ep["peak_at"][11:16] < "03:20"
    assert ep["responsible_process"]["name"] == "backup_compress"
    assert ep["responsible_process"]["pid"] == 2210
    assert ep["responsible_process"]["baseline_cpu_pct_30m_before"] < 1
    assert ep["truncated_by_window"] is False


def test_detector_finds_nothing_outside_the_incident(ds):
    for window in ("00:00/02:50", "03:20/24:00", "last 20h"):
        assert analysis.detect_cpu_hog(ds, window)["episode_count"] == 0, window


def test_detector_flags_an_episode_cut_by_the_window(ds):
    ep = analysis.detect_cpu_hog(ds, "03:00/04:00")["episodes"][0]
    assert ep["start"] == "2026-01-14T03:00:00Z" and ep["truncated_by_window"] is True


def test_detector_min_duration_filters_short_runs(ds):
    assert analysis.detect_cpu_hog(ds, "last 24h", min_duration="31m")["episode_count"] == 0
    assert analysis.detect_cpu_hog(ds, "last 24h", min_duration="30m")["episode_count"] == 1


def test_detector_is_deterministic(ds):
    assert analysis.detect_cpu_hog(ds, "last 24h") == analysis.detect_cpu_hog(ds, "last 24h")


def test_detector_bad_inputs(ds):
    with pytest.raises(ToolInputError, match="threshold_pct"):
        analysis.detect_cpu_hog(ds, "last 1h", threshold_pct=0)
    with pytest.raises(ToolInputError, match="min_duration"):
        analysis.detect_cpu_hog(ds, "last 1h", min_duration="soon")


def test_get_incident(ds):
    assert analysis.get_incident(ds, INCIDENT_ID)["responsible_process"]["name"] == "backup_compress"
    with pytest.raises(ToolInputError, match=INCIDENT_ID):  # message lists the known ids
        analysis.get_incident(ds, "nope")


# ------------------------------------------------------------------ query_metric


def test_query_metric_avg_buckets(ds):
    out = analysis.query_metric(ds, "cpu_util_pct", "02:00", "04:00", "avg", "5m")
    assert len(out["points"]) == 24
    assert out["step"] == "5m" and out["step_adjusted"] is False
    assert out["points"][0]["ts"] == "2026-01-14T02:00:00Z"
    hot = [p["value"] for p in out["points"] if "02:50" <= p["ts"][11:16] < "03:20"]
    assert len(hot) == 6 and min(hot) > 90


@pytest.mark.parametrize("agg", ["avg", "max", "min", "p95"])
def test_query_metric_aggs_are_ordered(ds, agg):
    out = analysis.query_metric(ds, "load_avg_1m", "00:00", "now", agg, "1h")
    assert len(out["points"]) == 24


def test_query_metric_agg_relationships(ds):
    get = lambda agg: analysis.query_metric(ds, "net_mbps", "10:00", "11:00", agg, "1h")["points"][0]["value"]  # noqa: E731
    assert get("min") <= get("avg") <= get("p95") <= get("max")


def test_query_metric_caps_points_and_says_so(ds):
    out = analysis.query_metric(ds, "cpu_util_pct", "now-24h", "now", "avg", "1m")
    assert len(out["points"]) <= MAX_POINTS
    assert out["step_adjusted"] is True and out["step"] == "5m"
    assert any("step increased" in n for n in out["notes"])


def test_query_metric_clamps_partial_range(ds):
    out = analysis.query_metric(ds, "cpu_util_pct", "now-2h", "now+1h", "avg", "1h")
    assert len(out["points"]) == 2 and out["notes"]


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"name": "cpu"}, "unknown metric 'cpu'; available: \\['cpu_util_pct'"),
        ({"agg": "median"}, "unknown agg"),
        ({"start": "04:00", "end": "03:00"}, "must be after"),
        ({"start": "2025-01-01T00:00Z", "end": "2025-01-02T00:00Z"}, "has no data"),
        ({"step": "fast"}, "bad duration"),
        ({"start": "whenever"}, "bad time"),
    ],
)
def test_query_metric_fixable_errors(ds, kwargs, match):
    args = {"name": "cpu_util_pct", "start": "02:00", "end": "04:00", "agg": "avg", "step": "5m", **kwargs}
    with pytest.raises(ToolInputError, match=match):
        analysis.query_metric(ds, **args)


# ------------------------------------------------------------------ top_processes / compare


def test_top_processes_instant_and_range(ds):
    at = analysis.top_processes(ds, "03:00", n=3)
    assert at["mode"] == "instant" and len(at["processes"]) == 3
    assert at["processes"][0]["name"] == "backup_compress"
    before = analysis.top_processes(ds, "02:00/02:30", n=15)
    assert before["mode"] == "range" and before["processes"][0]["name"] != "backup_compress"
    assert len(before["processes"]) == 15
    by_mem = analysis.top_processes(ds, "last 1h", n=1, sort_by="mem")
    assert by_mem["processes"][0]["name"] == "postgres"


def test_top_processes_now_uses_last_sample(ds):
    out = analysis.top_processes(ds, "now")
    assert out["window"]["start"] == "2026-01-14T23:59:00Z"


@pytest.mark.parametrize(
    "args, match",
    [
        (("03:00", 0, "cpu"), "n must be"),
        (("03:00", 5, "disk"), "unknown sort_by"),
        (("2027-01-01T00:00Z", 5, "cpu"), "has no data"),
    ],
)
def test_top_processes_errors(ds, args, match):
    with pytest.raises(ToolInputError, match=match):
        analysis.top_processes(ds, *args)


def test_compare_windows(ds):
    out = analysis.compare_windows(ds, "api_latency_ms", "02:00/02:30", "02:50/03:20")
    assert out["window_a"]["samples"] == out["window_b"]["samples"] == 30
    assert out["delta"]["mean"] > 300 and out["delta"]["mean_pct_change"] > 500
    assert out["delta"]["mean"] == pytest.approx(out["window_b"]["mean"] - out["window_a"]["mean"], abs=0.02)
    with pytest.raises(ToolInputError, match="unknown metric"):
        analysis.compare_windows(ds, "latency", "02:00/02:30", "02:50/03:20")
    with pytest.raises(ToolInputError, match="window_b"):
        analysis.compare_windows(ds, "cpu_util_pct", "02:00/02:30", "3am")


def test_catalog_has_reference_time(ds):
    cat = analysis.catalog(ds)
    assert cat["reference_time"] == "2026-01-15T00:00:00Z"
    assert cat["time_range"] == {"start": "2026-01-14T00:00:00Z", "end": "2026-01-15T00:00:00Z"}
    assert len(cat["process_samples"]["processes"]) == 15
