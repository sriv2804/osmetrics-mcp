"""The osmetrics MCP server: read-only tools, resources and a prompt over the dataset."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from . import analysis
from .analysis import ToolInputError
from .auth import StaticTokenVerifier
from .data import Dataset, default_dataset

INSTRUCTIONS = (
    "Read-only OS metrics for one synthetic host: 24 hours at 1-minute resolution. "
    "Times are UTC. 'now' and ranges like 'last 1h' resolve against the dataset's reference time "
    "(see the metrics://catalog resource), never the wall clock. Pass reference_time to a tool to set "
    "'now' for that call. "
    "To diagnose slowness: read the catalog, run detect_cpu_hog, then drill down with "
    "top_processes and compare_windows."
)

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

RangeText = Annotated[
    str,
    Field(
        description=(
            "Time range. 'last 1h', 'last 30m', 'START/END' or 'START to END', where START/END is an ISO "
            "timestamp (2026-01-14T02:50:00Z), 'HH:MM' on the dataset's day, 'now' or 'now-2h'."
        )
    ),
]


RefTime = Annotated[
    str | None,
    Field(
        description=(
            "Optional. What 'now' means for this call: an ISO timestamp (2026-01-14T03:30:00Z), 'HH:MM' on "
            "the dataset's day, or 'now-6h'. 'now', 'now-2h' and 'last 1h' then resolve against it. "
            "Omit to use the dataset's default reference time (see metrics://catalog)."
        )
    ),
]


def _ok(payload: dict) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, separators=(",", ":")))],
        structured_content=payload,
    )


def _run(fn, *args, **kwargs) -> CallToolResult:
    """Call ``fn``. A model-fixable input error becomes the SDK's ``ToolError``, which the SDK returns
    as a result with ``isError: true`` and the message. Any other exception is a real fault: the SDK
    logs the traceback and the model sees only a generic error."""
    try:
        return _ok(fn(*args, **kwargs))
    except ToolInputError as e:
        raise ToolError(str(e)) from None


def build_server(
    dataset: Dataset | None = None,
    *,
    token_verifier: StaticTokenVerifier | None = None,
    auth: AuthSettings | None = None,
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] | None = "WARNING",
) -> MCPServer:
    ds = dataset or default_dataset()
    mcp = MCPServer(
        "osmetrics",
        title="OS metrics (synthetic)",
        instructions=INSTRUCTIONS,
        version="0.1.0",
        token_verifier=token_verifier,
        auth=auth,
        log_level=log_level,
    )

    # ------------------------------------------------------------------ tools

    @mcp.tool(annotations=READ_ONLY)
    def list_metrics() -> CallToolResult:
        """List the host metrics (name, unit, meaning), the data's time range and its reference time ('now')."""
        return _run(analysis.list_metrics, ds)

    @mcp.tool(annotations=READ_ONLY)
    def query_metric(
        name: Annotated[str, Field(description="Metric name from list_metrics, e.g. 'cpu_util_pct'.")],
        start: Annotated[
            str, Field(description="Range start: ISO timestamp, 'HH:MM' on the dataset's day, or 'now-2h'.")
        ],
        end: Annotated[str, Field(description="Range end (exclusive), same forms as start. 'now' = end of data.")] = "now",
        agg: Annotated[
            Literal["avg", "max", "min", "p95"], Field(description="How to aggregate the 1m samples in each step.")
        ] = "avg",
        step: Annotated[str, Field(description="Bucket size, e.g. '1m', '5m', '1h'. Minimum 1m.")] = "5m",
        reference_time: RefTime = None,
    ) -> CallToolResult:
        """Return one metric as a time series aggregated on the server.

        The result has at most 300 points. If the range and step would give more, the server widens
        the step and says so in 'notes' and 'step_adjusted'.
        """
        return _run(analysis.query_metric, ds, name, start, end, agg, step, reference_time)

    @mcp.tool(annotations=READ_ONLY)
    def top_processes(
        at_or_range: Annotated[
            str,
            Field(
                description=(
                    "A single time ('03:00', an ISO timestamp, 'now-21h') for one 1m sample, or a range "
                    "('last 1h', '02:50/03:20') to average over."
                )
            ),
        ],
        n: Annotated[int, Field(description="How many processes to return (1-15).", ge=1, le=15)] = 5,
        sort_by: Annotated[Literal["cpu", "mem"], Field(description="Sort by CPU or memory share.")] = "cpu",
        reference_time: RefTime = None,
    ) -> CallToolResult:
        """Top processes by CPU or memory share at a moment or averaged over a range."""
        return _run(analysis.top_processes, ds, at_or_range, n, sort_by, reference_time)

    @mcp.tool(annotations=READ_ONLY)
    def detect_cpu_hog(
        window: RangeText = "last 24h",
        threshold_pct: Annotated[
            float, Field(description="Host CPU % at or above which a minute counts as hot.", gt=0, le=100)
        ] = 85,
        min_duration: Annotated[
            str, Field(description="Shortest run of hot minutes to report, e.g. '5m'.")
        ] = "5m",
        reference_time: RefTime = None,
    ) -> CallToolResult:
        """Find episodes where host CPU stayed at or above a threshold, deterministically.

        Each episode has its start, end, peak, the responsible process (largest mean CPU share during
        the episode, with its baseline from the 30 minutes before), and an id readable as
        incidents://{id}.
        """
        return _run(analysis.detect_cpu_hog, ds, window, threshold_pct, min_duration, reference_time)

    @mcp.tool(annotations=READ_ONLY)
    def compare_windows(
        metric: Annotated[str, Field(description="Metric name from list_metrics.")],
        window_a: Annotated[str, Field(description="Baseline range, e.g. '02:00/02:30'. Same forms as window.")],
        window_b: Annotated[str, Field(description="Range to compare against the baseline, e.g. '02:50/03:20'.")],
        reference_time: RefTime = None,
    ) -> CallToolResult:
        """Compare one metric across two time ranges: mean and max of each, and the delta (b minus a)."""
        return _run(analysis.compare_windows, ds, metric, window_a, window_b, reference_time)

    # -------------------------------------------------------------- resources

    @mcp.resource(
        "metrics://catalog",
        name="catalog",
        description="Schema, units, time range and reference time ('now') of the dataset.",
        mime_type="application/json",
    )
    def catalog() -> str:
        payload = analysis.catalog(ds)
        payload["incidents"] = [f"incidents://{i}" for i in analysis.list_incident_ids(ds)]
        return json.dumps(payload, indent=2)

    @mcp.resource(
        "incidents://{incident_id}",
        name="incident",
        description="Detector output for one CPU-hog episode (default threshold), by id from detect_cpu_hog.",
        mime_type="application/json",
    )
    def incident(incident_id: str) -> str:
        try:
            return json.dumps(analysis.get_incident(ds, incident_id), indent=2)
        except ToolInputError as e:  # unknown id: a -32602 error whose message lists the known ids
            raise ResourceNotFoundError(str(e)) from None

    # ----------------------------------------------------------------- prompt

    @mcp.prompt(
        title="Diagnose host slowness",
        description="Step-by-step plan for answering a question about host performance with these tools.",
    )
    def diagnose_host(
        question: Annotated[str, Field(description="The user's question, e.g. 'Why was the host slow at 3am?'")],
    ) -> str:
        return (
            f"Question: {question}\n\n"
            "Answer it from the osmetrics server's data, in this order:\n"
            "1. Call list_metrics (or use the metrics://catalog resource if it is already in your context). "
            "Note the metric names, the time range and the reference time: 'now' and 'last ...' ranges are "
            "relative to it, not to today's date. Times are UTC.\n"
            "2. Call detect_cpu_hog over the window the question is about (or 'last 24h'). Note each "
            "episode's start, end, peak and responsible process.\n"
            "3. For the episode that matches the question, call top_processes over the episode's range to "
            "confirm which process used the CPU, and once for a normal range just before it.\n"
            "4. Call compare_windows for cpu_util_pct, load_avg_1m and api_latency_ms with window_a = a "
            "normal range before the episode and window_b = the episode.\n"
            "5. Answer in a few sentences: when it happened, how bad it was (numbers with units), which "
            "process caused it, and what it did to the rest of the host. Say if no episode matches.\n"
            "Use only numbers the tools returned. If a tool returns an error, fix the input as the message "
            "says and try again."
        )

    return mcp
