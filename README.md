# osmetrics-mcp

A small, read-only [Model Context Protocol](https://modelcontextprotocol.io) server that serves OS metrics for one host. An MCP client such as Claude Desktop, Claude Code or the MCP Inspector can ask it questions like "why was the host slow around 3 am?" and get answers backed by numbers.

The data is **synthetic**: a seeded generator writes a 24-hour dataset at 1-minute resolution (UTC) with one planted incident. From 02:50 to 03:20, a process called `backup_compress` pushes host CPU above 90%, the load average climbs, and `api_server` is starved, so its CPU share drops and its latency rises.

Built on the official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (`mcp` 2.x, `MCPServer`).

## What it serves

### Tools (all read-only)

| Tool | What it does |
|---|---|
| `list_metrics()` | Metric names, units and meanings, plus the data's time range and reference time. |
| `query_metric(name, start, end="now", agg="avg", step="5m")` | One metric as a time series, aggregated on the server (`avg`, `max`, `min`, `p95`). At most 300 points: if the range and step would give more, the server widens the step and says so. |
| `top_processes(at_or_range, n=5, sort_by="cpu")` | Top processes by CPU or memory share, either at one moment or averaged over a range. |
| `detect_cpu_hog(window="last 24h", threshold_pct=85, min_duration="5m")` | A deterministic detector. Each episode comes back with its start, end, peak, the responsible process (with that process's baseline beforehand) and an id. |
| `compare_windows(metric, window_a, window_b)` | Mean and max of one metric in two ranges, and the delta (b − a). |

**Time inputs.** The dataset has a fixed reference time: "now" is the end of the data, `2026-01-15T00:00:00Z`. Relative inputs resolve against it, never against the wall clock. Accepted forms:

- instants: ISO timestamps (`2026-01-14T02:50:00Z`), `HH:MM` on the dataset's day, `now`, `now-2h`;
- ranges: `last 1h`, `START/END` (e.g. `02:30/03:30`) or `START to END`. Ranges are half-open, `[start, end)`.

**Choosing "now" per call.** `query_metric`, `top_processes`, `detect_cpu_hog` and `compare_windows` take an optional `reference_time` argument. When a client passes one, `now`, `now-2h` and `last 1h` resolve against it for that call only. When it's omitted, the dataset default applies. The argument takes an ISO timestamp, `HH:MM`, or `now-6h` (relative to the default). Every response echoes the `reference_time` it used and a `reference_time_source` of `client` or `dataset_default`. Absolute times are unaffected. For example, `detect_cpu_hog(window="last 1h", reference_time="2026-01-14T03:30:00Z")` scans 02:30–03:30.

### Resources

- `metrics://catalog`: the schema, units, time range, reference time, process list, limits and known incident ids.
- `incidents://{incident_id}`: the detector output for one episode, e.g. `incidents://cpu-hog-20260114T0250Z`.

### Prompt

- `diagnose_host(question)`: tells the model to call `list_metrics` (or use the catalog if it's attached), run the detector, then drill down with `top_processes` and `compare_windows`, and answer using only numbers the tools returned.

## Running it

Requires Python 3.11+ and the `mcp` package (`pip install "mcp>=2.4,<3"`, or `pip install -e .` from this folder). The data ships in `osmetrics_mcp/data/`. To regenerate it (the output is byte-identical every time):

```bash
python -m osmetrics_mcp.generate
```

### stdio (default)

```bash
python -m osmetrics_mcp
```

There is no auth on stdio: the client starts the server as its own child process.

### Streamable HTTP

```bash
export OSMETRICS_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m osmetrics_mcp --http --port 8765        # serves http://127.0.0.1:8765/mcp
```

Every request must carry `Authorization: Bearer <OSMETRICS_TOKEN>`. If the token is missing or wrong, the server returns 401. The server refuses to start if `OSMETRICS_TOKEN` is not set. It binds to `127.0.0.1` unless you pass `--host`. See `.env.example` for the variable name, and never commit a real `.env`.

### Claude Desktop

Add this to `claude_desktop_config.json` (Settings → Developer → Edit Config), using absolute paths:

```json
{
  "mcpServers": {
    "osmetrics": {
      "command": "/absolute/path/to/python3",
      "args": ["-m", "osmetrics_mcp"],
      "env": { "PYTHONPATH": "/absolute/path/to/osmetrics-mcp" }
    }
  }
}
```

Restart Claude Desktop, then ask: *"Why was the host slow around 3 am?"* You can also pick the `diagnose_host` prompt from the prompt menu.

Claude Code:

```bash
claude mcp add osmetrics --env PYTHONPATH="$PWD" -- python3 -m osmetrics_mcp
```

### MCP Inspector

The Inspector needs Node.js:

```bash
npx @modelcontextprotocol/inspector python3 -m osmetrics_mcp
```

To inspect the HTTP server instead, start it as above. In the Inspector, choose the *Streamable HTTP* transport, enter the URL `http://127.0.0.1:8765/mcp`, and add an `Authorization: Bearer …` header.

## Tests

```bash
pip install pytest
python -m pytest
```

The suite covers:

- data and time-range parsing, including relative ranges against the reference time, and a check that the generator reproduces the committed files byte for byte;
- the detector: it finds the planted episode with the right process and window, and nothing outside it;
- the protocol, through the SDK's in-memory client: listing tools, calling each one, reading the resources, getting the prompt, and error results;
- HTTP auth against a real local server: no token and wrong tokens get 401, and the right token works end to end with the SDK client.

## Design notes

- **Aggregation and output caps on the server.** The model never receives raw 1-minute rows. `query_metric` buckets and aggregates on the server, and returns at most 300 points. If a request would exceed that, the step is widened to the next sensible size (1m, 2m, 5m, 10m, 15m, 30m, 1h, …), and `step_adjusted` and `notes` say so, so the model knows what it got. `top_processes` is capped at 15 rows. The detector returns episode summaries, not samples.
- **Errors the model can fix.** An unknown metric, a bad or empty time range, an unknown `agg`, and similar problems come back as a normal tool result with `isError: true` and a message that says what to do. For example: `unknown metric 'cpu'; available: ['cpu_util_pct', ...]`. Ranges that only partly overlap the data are clamped, and the clamp is noted. Only genuine faults raise. The SDK logs those and shows the model a generic error. An unknown `incidents://` id is a resource-not-found error that lists the known ids.
- **Read-only by design.** No tool writes anything. Every tool is annotated `readOnlyHint: true`, `idempotentHint: true` and `openWorldHint: false`. The data is loaded once from CSV into memory.
- **Auth over HTTP only.** stdio needs no auth, because the client process owns the server. Over Streamable HTTP, the SDK's bearer middleware checks every request against `OSMETRICS_TOKEN` using a constant-time comparison (`hmac.compare_digest`). The token is never logged, never echoed in errors, and never kept on the request's auth object.

## Layout

```
osmetrics_mcp/
  __main__.py    CLI: stdio by default, --http for Streamable HTTP
  server.py      MCPServer: tools, resources, prompt
  analysis.py    query, aggregation, caps, detector, compare (pure functions)
  timeparse.py   instants, ranges and durations against the reference time
  data.py        CSV loader and metric catalog
  auth.py        bearer-token verifier for HTTP
  generate.py    seeded data generator
  data/          host_metrics.csv, process_samples.csv
tests/
```

See [EXECUTION_FLOW.md](EXECUTION_FLOW.md) for one request traced end to end.

## License

MIT. See [LICENSE](LICENSE).
