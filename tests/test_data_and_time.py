"""Dataset shape and time-range parsing, including relative ranges against the reference time."""

from datetime import datetime, timedelta, timezone

import pytest

from osmetrics_mcp import generate
from osmetrics_mcp.data import METRICS, load
from osmetrics_mcp.timeparse import TimeParseError, is_range, parse_duration, parse_instant, parse_range

UTC = timezone.utc
REF = datetime(2026, 1, 15, 0, 0, tzinfo=UTC)


# ------------------------------------------------------------------ data


def test_dataset_shape(ds):
    assert len(ds) == 24 * 60
    assert ds.start == datetime(2026, 1, 14, 0, 0, tzinfo=UTC)
    assert ds.reference_time == REF  # 'now' = end of the data
    assert set(ds.series) == set(METRICS)
    assert all(len(v) == len(ds) for v in ds.series.values())
    assert all(len(p) == 15 for p in ds.processes)
    names = {p.name for p in ds.processes[0]}
    assert {"backup_compress", "api_server"} <= names


def test_timestamps_are_contiguous_minutes(ds):
    steps = {b - a for a, b in zip(ds.timestamps, ds.timestamps[1:])}
    assert steps == {timedelta(minutes=1)}


def test_generator_is_seeded_and_matches_committed_files(tmp_path):
    generate.write(tmp_path)
    for name in (generate.HOST_FILE, generate.PROC_FILE):
        assert (tmp_path / name).read_bytes() == (generate.DATA_DIR / name).read_bytes()


def test_values_are_in_range(ds):
    for name in ("cpu_util_pct", "mem_used_pct"):
        assert all(0 <= v <= 100 for v in ds.series[name])
    assert all(v >= 0 for v in ds.series["load_avg_1m"])


def test_incident_planted_only_0250_to_0320(ds):
    cpu = ds.series["cpu_util_pct"]
    i0 = ds.index_of(datetime(2026, 1, 14, 2, 50, tzinfo=UTC))
    i1 = ds.index_of(datetime(2026, 1, 14, 3, 20, tzinfo=UTC))
    assert all(v > 90 for v in cpu[i0:i1])
    assert all(v < 60 for i, v in enumerate(cpu) if not i0 <= i < i1)
    # load rises and the API is starved during the incident
    assert max(ds.series["load_avg_1m"][i0:i1]) > 3 * max(ds.series["load_avg_1m"][: i0 - 30])
    api = lambda i: next(p.cpu_pct for p in ds.processes[i] if p.name == "api_server")  # noqa: E731
    assert sum(api(i) for i in range(i0, i1)) < 0.5 * sum(api(i) for i in range(i0 - 30, i0))


def test_load_reads_a_regenerated_copy(tmp_path):
    generate.write(tmp_path)
    copy = load(tmp_path)
    assert len(copy) == 1440 and copy.reference_time == REF


# ------------------------------------------------------------------ time parsing


@pytest.fixture
def ctx(ds):
    return ds.time_context


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-01-14T02:50:00Z", datetime(2026, 1, 14, 2, 50, tzinfo=UTC)),
        ("2026-01-14T02:50", datetime(2026, 1, 14, 2, 50, tzinfo=UTC)),  # naive = UTC
        ("2026-01-14T08:20:00+05:30", datetime(2026, 1, 14, 2, 50, tzinfo=UTC)),
        ("now", REF),
        ("NOW", REF),
        ("now-1h", REF - timedelta(hours=1)),
        ("now - 90m", REF - timedelta(minutes=90)),
        ("03:00", datetime(2026, 1, 14, 3, 0, tzinfo=UTC)),
        ("3:05", datetime(2026, 1, 14, 3, 5, tzinfo=UTC)),
        ("24:00", REF),
    ],
)
def test_parse_instant(ctx, text, expected):
    assert parse_instant(text, ctx) == expected


def test_relative_ranges_use_reference_time_not_wall_clock(ctx):
    assert parse_range("last 1h", ctx) == (REF - timedelta(hours=1), REF)
    assert parse_range("last 30m", ctx) == (REF - timedelta(minutes=30), REF)
    assert parse_range("past 2 hours", ctx) == (REF - timedelta(hours=2), REF)
    assert parse_range("last 1d", ctx) == (REF - timedelta(days=1), REF)


@pytest.mark.parametrize(
    "text, start, end",
    [
        ("02:30/03:30", (2, 30), (3, 30)),
        ("02:30 to 03:30", (2, 30), (3, 30)),
        ("2026-01-14T02:30:00Z/2026-01-14T03:30:00Z", (2, 30), (3, 30)),
    ],
)
def test_explicit_ranges(ctx, text, start, end):
    s, e = parse_range(text, ctx)
    assert (s.hour, s.minute) == start and (e.hour, e.minute) == end


def test_range_ending_at_now(ctx):
    assert parse_range("now-2h/now", ctx) == (REF - timedelta(hours=2), REF)


@pytest.mark.parametrize("text", ["yesterday", "last", "last 5 parsecs", "03:30/02:30", "25:00/26:00", ""])
def test_bad_ranges(ctx, text):
    with pytest.raises(TimeParseError):
        parse_range(text, ctx)


@pytest.mark.parametrize("text", ["tomorrow", "2026-13-01T00:00Z", "now-", "now-xyz"])
def test_bad_instants(ctx, text):
    with pytest.raises(TimeParseError):
        parse_instant(text, ctx)


def test_parse_duration():
    assert parse_duration("5m") == timedelta(minutes=5)
    assert parse_duration("90s") == timedelta(seconds=90)
    assert parse_duration("2 hours") == timedelta(hours=2)
    for bad in ("0m", "5", "m", "-1h"):
        with pytest.raises(TimeParseError):
            parse_duration(bad)


def test_is_range():
    assert is_range("last 1h") and is_range("02:00/03:00") and is_range("02:00 to 03:00")
    assert not is_range("03:00") and not is_range("now-1h") and not is_range("2026-01-14T03:00:00Z")
