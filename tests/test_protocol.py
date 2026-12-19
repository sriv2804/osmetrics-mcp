"""End to end through the SDK's in-memory client: tools, resources, prompt, error results."""

import json

import pytest
from mcp import Client, MCPError

from osmetrics_mcp.server import build_server

pytestmark = pytest.mark.anyio

EXPECTED_TOOLS = {"list_metrics", "query_metric", "top_processes", "detect_cpu_hog", "compare_windows"}


@pytest.fixture
async def client(ds):
    async with Client(build_server(ds), raise_exceptions=True) as c:
        yield c


def _payload(result) -> dict:
    assert result.is_error is not True, result.content
    data = json.loads(result.content[0].text)
    assert data == result.structured_content  # text and structured forms agree
    return data


async def test_list_tools(client):
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == EXPECTED_TOOLS
    for t in tools.values():
        assert t.description, t.name
        assert t.annotations.read_only_hint is True
        for prop in t.input_schema.get("properties", {}).values():
            assert prop.get("description"), f"{t.name}: undocumented parameter"
    assert tools["query_metric"].input_schema["properties"]["agg"]["enum"] == ["avg", "max", "min", "p95"]
    assert tools["query_metric"].input_schema["required"] == ["name", "start"]


async def test_call_list_metrics(client):
    data = _payload(await client.call_tool("list_metrics", {}))
    assert data["reference_time"] == "2026-01-15T00:00:00Z"
    assert {m["name"] for m in data["metrics"]} >= {"cpu_util_pct", "load_avg_1m"}


async def test_call_query_metric(client):
    data = _payload(
        await client.call_tool("query_metric", {"name": "cpu_util_pct", "start": "02:00", "end": "04:00", "agg": "max"})
    )
    assert data["agg"] == "max" and len(data["points"]) == 24


async def test_call_query_metric_reports_step_increase(client):
    data = _payload(await client.call_tool("query_metric", {"name": "net_mbps", "start": "now-24h", "step": "1m"}))
    assert data["step_adjusted"] is True and len(data["points"]) <= 300


async def test_call_top_processes(client):
    data = _payload(await client.call_tool("top_processes", {"at_or_range": "02:50/03:20", "n": 3}))
    assert [p["name"] for p in data["processes"]][0] == "backup_compress"


async def test_call_detect_cpu_hog(client):
    data = _payload(await client.call_tool("detect_cpu_hog", {"window": "last 24h"}))
    assert data["episode_count"] == 1
    assert data["episodes"][0]["responsible_process"]["name"] == "backup_compress"


async def test_call_compare_windows(client):
    data = _payload(
        await client.call_tool(
            "compare_windows", {"metric": "load_avg_1m", "window_a": "02:00/02:30", "window_b": "02:50/03:20"}
        )
    )
    assert data["delta"]["mean"] > 5


@pytest.mark.parametrize(
    "tool, args, needle",
    [
        ("query_metric", {"name": "cpu", "start": "now-1h"}, "unknown metric 'cpu'; available: ['cpu_util_pct'"),
        ("query_metric", {"name": "cpu_util_pct", "start": "04:00", "end": "03:00"}, "must be after"),
        ("detect_cpu_hog", {"window": "yesterday"}, "bad time range 'yesterday'"),
        ("compare_windows", {"metric": "cpu_util_pct", "window_a": "1999-01-01T00:00Z/1999-01-02T00:00Z",
                             "window_b": "last 1h"}, "has no data"),
        ("top_processes", {"at_or_range": "03:00", "sort_by": "disk"}, "sort_by"),  # schema validation
        ("query_metric", {"start": "now-1h"}, "name"),  # missing required argument
    ],
)
async def test_fixable_errors_come_back_as_error_results(client, tool, args, needle):
    result = await client.call_tool(tool, args)
    assert result.is_error is True
    assert needle in result.content[0].text


async def test_read_catalog_resource(client):
    resources = {str(r.uri) for r in (await client.list_resources()).resources}
    assert "metrics://catalog" in resources
    templates = {t.uri_template for t in (await client.list_resource_templates()).resource_templates}
    assert "incidents://{incident_id}" in templates

    cat = json.loads((await client.read_resource("metrics://catalog")).contents[0].text)
    assert cat["reference_time"] == "2026-01-15T00:00:00Z"
    assert cat["incidents"] == ["incidents://cpu-hog-20260114T0250Z"]
    assert {m["name"] for m in cat["metrics"]} >= {"cpu_util_pct", "mem_used_pct", "net_mbps"}


async def test_read_incident_resource(client):
    ep = json.loads((await client.read_resource("incidents://cpu-hog-20260114T0250Z")).contents[0].text)
    assert ep["start"] == "2026-01-14T02:50:00Z" and ep["responsible_process"]["name"] == "backup_compress"


async def test_unknown_incident_is_a_clear_error(client):
    with pytest.raises(MCPError, match="known incidents: \\['cpu-hog-20260114T0250Z'\\]"):
        await client.read_resource("incidents://nope")


async def test_diagnose_host_prompt(client):
    prompts = {p.name: p for p in (await client.list_prompts()).prompts}
    assert [a.name for a in prompts["diagnose_host"].arguments] == ["question"]
    got = await client.get_prompt("diagnose_host", {"question": "Why was the host slow around 3 am?"})
    text = got.messages[0].content.text
    assert "Why was the host slow around 3 am?" in text
    order = [text.index(s) for s in ("metrics://catalog", "detect_cpu_hog", "top_processes", "compare_windows")]
    assert order == sorted(order)
