# Execution flow: "Why was the host slow?"

## One request, end to end

1. **The user asks Claude Desktop:** "Why was the host slow around 3 am?"
2. **Claude Desktop has already started the server.** At launch, it ran `python -m osmetrics_mcp` as a child process and talks to it over stdin/stdout (stdio). During the handshake it learned the server's tools, resources and prompt.
3. **The model orients itself.** It calls `list_metrics` (or uses the `metrics://catalog` resource, if Claude Desktop attached it) and learns the metric names, the units, and that "now" is the end of the data (2026-01-15 00:00 UTC), so "3 am" means 2026-01-14 03:00. A client with its own idea of "now" can pass `reference_time` to any tool that takes times, and relative ranges then resolve against that for the one call.
4. **It runs the detector.** It calls `detect_cpu_hog(window="last 24h")`. The server scans one-minute CPU samples for runs at or above 85% lasting at least 5 minutes. It returns one episode: 02:50–03:20, peak about 96%, responsible process `backup_compress`, whose CPU was 0.3% in the half hour before.
5. **It confirms the culprit.** It calls `top_processes("02:50/03:20")`, which averages each process over that range on the server and returns the top 5. `backup_compress` is first, with about 77% of the host's CPU.
6. **It measures the impact.** It calls `compare_windows` for `api_latency_ms` and `load_avg_1m`, comparing 02:00–02:30 with 02:50–03:20. Latency rose from about 38 ms to about 452 ms, and load from about 1.7 to about 12.
7. **If it asks badly, it gets a hint, not a crash.** For example, `query_metric(name="cpu")` returns an error result: "unknown metric 'cpu'; available: [...]". The model corrects itself and retries.
8. **Every reply is small.** The server aggregates before it answers, and series are capped at 300 points, so a whole day costs a few kilobytes, not 1,440 raw rows per metric.
9. **Claude answers the user:** a 30-minute CPU saturation from 02:50 to 03:20, caused by `backup_compress`, which starved `api_server` and pushed its latency up about 12×.

Over HTTP the flow is the same, except that the client connects to `http://127.0.0.1:8765/mcp` and must send `Authorization: Bearer <token>` on every request.

## The pieces

```
 ┌──────────────────────┐
 │ Claude Desktop       │  host app + model
 │  └─ MCP client       │  (SDK ClientSession)
 └─────────┬────────────┘
           │ stdio (default)  ─or─  Streamable HTTP + Bearer token
 ┌─────────▼────────────┐
 │ osmetrics MCP server │  server.py: tools, resources, prompt
 │  ├─ analysis.py      │  aggregation, caps, detector
 │  ├─ timeparse.py     │  "last 1h", "03:00" → fixed reference time
 │  └─ data.py          │  loads CSV into memory once
 └─────────┬────────────┘
           │ read-only
 ┌─────────▼────────────┐
 │ data/*.csv           │  synthetic 24 h, 1-minute samples
 └──────────────────────┘
```

## Where things happen

- **Auth:** `auth.py` holds the constant-time token check. The SDK's bearer middleware, wired up in `__main__.py`, sends the 401s. Auth applies over HTTP only.
- **Aggregation and caps:** `analysis.py` does the server-side bucketing (avg/max/min/p95), enforces the 300-point cap with the step widening it reports, and caps `top_processes` at 15 rows.
- **Error handling:** `analysis.py` raises the errors a model can fix, and `server.py` turns them into `isError` results (or resource-not-found for unknown incidents). Real faults are left to the SDK, which logs them.
- **Timeouts:** the server sets none, because every call is an in-memory lookup that finishes in milliseconds. Request timeouts belong to the client: Claude Desktop, or agentflow in Phase 2.
