"""Time and duration parsing, always relative to the dataset's reference time.

Nothing here reads the wall clock. "now" is the dataset's reference time.

Accepted forms
--------------
Instants (``parse_instant``):
  * ISO 8601: ``2026-01-14T02:50:00Z``, ``2026-01-14T02:50``, ``2026-01-14T02:50+00:00``
    (no offset means UTC)
  * ``now``, ``now-1h``, ``now-90m``
  * time of day ``HH:MM`` on the dataset's day, e.g. ``03:00``

Ranges (``parse_range``):
  * ``last 1h``, ``last 30m``, ``last 1d``
  * ``<instant>/<instant>``, e.g. ``02:30/03:30`` or ``2026-01-14T02:00Z/now``
  * ``<instant> to <instant>``

Durations (``parse_duration``): ``90s``, ``5m``, ``1h``, ``1d`` (also ``5min``, ``2 hours``).

All ranges are half-open: ``[start, end)``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


class TimeParseError(ValueError):
    """The input could not be understood as a time, range or duration."""


_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
}  # fmt: skip
_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-z]+)\s*$")
_NOW_RE = re.compile(r"^now\s*(?:([+-])\s*(.+))?$")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_LAST_RE = re.compile(r"^(?:last|past)\s+(.+)$")

RANGE_HELP = "use 'last 1h', 'START/END' (e.g. '02:30/03:30' or ISO timestamps) or 'START to END'"
INSTANT_HELP = "use an ISO timestamp like '2026-01-14T03:00:00Z', 'HH:MM', 'now' or 'now-2h'"


def parse_duration(text: str) -> timedelta:
    match = _DURATION_RE.match(str(text).lower())
    if not match or match.group(2) not in _UNIT_SECONDS:
        raise TimeParseError(f"bad duration '{text}'; use forms like '90s', '5m', '1h', '1d'")
    seconds = float(match.group(1)) * _UNIT_SECONDS[match.group(2)]
    if seconds <= 0:
        raise TimeParseError(f"duration '{text}' must be positive")
    return timedelta(seconds=seconds)


@dataclass(frozen=True)
class TimeContext:
    """The dataset's clock: 'now' is ``reference``; ``day`` anchors bare HH:MM times."""

    reference: datetime
    day_start: datetime


def parse_instant(text: str, ctx: TimeContext) -> datetime:
    raw = str(text).strip()
    low = raw.lower()
    if not raw:
        raise TimeParseError(f"empty time; {INSTANT_HELP}")

    now_match = _NOW_RE.match(low)
    if now_match:
        sign, amount = now_match.groups()
        if sign is None:
            return ctx.reference
        delta = parse_duration(amount)
        return ctx.reference - delta if sign == "-" else ctx.reference + delta

    hhmm = _HHMM_RE.match(raw)
    if hhmm:
        hour, minute, second = int(hhmm.group(1)), int(hhmm.group(2)), int(hhmm.group(3) or 0)
        if hour == 24 and minute == 0 and second == 0:
            return ctx.day_start + timedelta(days=1)
        if hour > 23 or minute > 59 or second > 59:
            raise TimeParseError(f"bad time of day '{text}'; {INSTANT_HELP}")
        return ctx.day_start + timedelta(hours=hour, minutes=minute, seconds=second)

    iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        raise TimeParseError(f"bad time '{text}'; {INSTANT_HELP}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_range(text: str, ctx: TimeContext) -> tuple[datetime, datetime]:
    raw = str(text).strip()
    low = raw.lower()
    last = _LAST_RE.match(low)
    if last:
        return ctx.reference - parse_duration(last.group(1)), ctx.reference

    for sep in ("/", " to "):
        if sep in low:
            idx = low.index(sep)
            start_s, end_s = raw[:idx], raw[idx + len(sep) :]
            start, end = parse_instant(start_s, ctx), parse_instant(end_s, ctx)
            if end <= start:
                raise TimeParseError(f"range '{text}' ends before it starts")
            return start, end
    raise TimeParseError(f"bad time range '{text}'; {RANGE_HELP}")


def is_range(text: str) -> bool:
    low = str(text).strip().lower()
    return bool(_LAST_RE.match(low)) or "/" in low or " to " in low


def fmt(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes and minutes % 1440 == 0:
        return f"{minutes // 1440}d"
    if minutes and minutes % 60 == 0:
        return f"{minutes // 60}h"
    if minutes:
        return f"{minutes}m"
    return f"{int(delta.total_seconds())}s"
