"""A client-supplied reference_time replaces 'now' for one call; without it the dataset default applies."""

import json

import pytest
from mcp import Client

from osmetrics_mcp import analysis
from osmetrics_mcp.analysis import ToolInputError
from osmetrics_mcp.server import build_server

DEFAULT_REF = "2026-01-15T00:00:00Z"
CLIENT_REF = "2026-01-14T03:30:00Z"


# ------------------------------------------------------------------ analysis layer


def test_default_is_the_dataset_reference_time(ds):
    out = analysis.detect_cpu_hog(ds, "last 1h")
    assert out["reference_time"] == DEFAULT_REF
    assert out["reference_time_source"] == "dataset_default"
    assert out["window"] == {"start": "2026-01-14T23:00:00Z", "end": DEFAULT_REF}
    assert out["episode_count"] == 0


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_reference_time_means_default(ds, blank):
    assert analysis.detect_cpu_hog(ds, "last 1h", reference_time=blank)["reference_time"] == DEFAULT_REF


def test_client_reference_time_moves_last_ranges(ds):
    out = analysis.detect_cpu_hog(ds, "last 1h", reference_time=CLIENT_REF)
    assert out["reference_time"] == CLIENT_REF and out["reference_time_source"] == "client"
    assert out["window"] == {"start": "2026-01-14T02:30:00Z", "end": CLIENT_REF}
    ep = out["episodes"][0]
    assert ep["start"] == "2026-01-14T02:50:00Z" and ep["end"] == "2026-01-14T03:20:00Z"
    assert ep["truncated_by_window"] is False


def test_client_reference_time_moves_now_offsets(ds):
    out = analysis.query_metric(ds, "cpu_util_pct", "now-1h", "now", "avg", "30m", reference_time=CLIENT_REF)
    assert [p["ts"] for p in out["points"]] == ["2026-01-14T02:30:00Z", "2026-01-14T03:00:00Z"]
    assert out["reference_time"] == CLIENT_REF


def test_top_processes_now_with_client_reference(ds):
    out = analysis.top_processes(ds, "now", n=1, reference_time="2026-01-14T03:00:00Z")
    assert out["window"] == {"start": "2026-01-14T02:59:00Z", "end": "2026-01-14T03:00:00Z"}
    assert out["processes"][0]["name"] == "backup_compress"


def test_compare_windows_with_client_reference(ds):
    out = analysis.compare_windows(ds, "load_avg_1m", "now-90m/now-60m", "last 30m", reference_time="03:20")
    assert out["window_a"]["start"] == "2026-01-14T01:50:00Z"
    assert (out["window_b"]["start"], out["window_b"]["end"]) == ("2026-01-14T02:50:00Z", "2026-01-14T03:20:00Z")
    assert out["delta"]["mean"] > 5


@pytest.mark.parametrize(
    "ref, expected",
    [
        ("2026-01-14T03:30:00Z", "2026-01-14T03:30:00Z"),
        ("2026-01-14T09:00:00+05:30", "2026-01-14T03:30:00Z"),
        ("03:30", "2026-01-14T03:30:00Z"),
        ("now-6h", "2026-01-14T18:00:00Z"),  # relative to the dataset default
    ],
)
def test_reference_time_forms(ds, ref, expected):
    assert analysis.detect_cpu_hog(ds, "last 1h", reference_time=ref)["reference_time"] == expected


def test_absolute_times_ignore_reference_time(ds):
    a = analysis.detect_cpu_hog(ds, "02:00/04:00")
    b = analysis.detect_cpu_hog(ds, "02:00/04:00", reference_time="12:00")
    assert a["episodes"] == b["episodes"]


def test_bad_reference_time_is_fixable(ds):
    with pytest.raises(ToolInputError, match="reference_time: bad time 'yesterday'"):
        analysis.detect_cpu_hog(ds, "last 1h", reference_time="yesterday")


def test_reference_time_outside_data_explains_itself(ds):
    with pytest.raises(ToolInputError, match="'now' for this call = 2026-12-19T00:00:00Z"):
        analysis.detect_cpu_hog(ds, "last 1h", reference_time="2026-12-19T00:00:00Z")


def test_reference_time_is_per_call_not_sticky(ds):
    analysis.detect_cpu_hog(ds, "last 1h", reference_time=CLIENT_REF)
    assert analysis.detect_cpu_hog(ds, "last 1h")["reference_time"] == DEFAULT_REF


# ------------------------------------------------------------------ over the protocol


@pytest.mark.anyio
async def test_reference_time_over_mcp(ds):
    async with Client(build_server(ds), raise_exceptions=True) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        for name in ("query_metric", "top_processes", "detect_cpu_hog", "compare_windows"):
            props = tools[name].input_schema["properties"]
            assert "reference_time" in props and props["reference_time"]["description"]
            assert "reference_time" not in tools[name].input_schema.get("required", [])

        res = await client.call_tool("detect_cpu_hog", {"window": "last 1h", "reference_time": CLIENT_REF})
        assert res.is_error is not True
        assert res.structured_content["episodes"][0]["responsible_process"]["name"] == "backup_compress"

        res = await client.call_tool("detect_cpu_hog", {"window": "last 1h"})
        assert res.structured_content["reference_time"] == DEFAULT_REF

        res = await client.call_tool("query_metric", {"name": "cpu_util_pct", "start": "now-1h", "reference_time": "soon"})
        assert res.is_error is True and "reference_time" in res.content[0].text

        cat = json.loads((await client.read_resource("metrics://catalog")).contents[0].text)
        assert cat["reference_time_override"]["default"] == DEFAULT_REF
