"""Time helpers. Everything is stored in UTC; ShopGoodwill reports Pacific local time."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def sgw_local_to_utc(s: str | None) -> datetime | None:
    """ShopGoodwill endTime/startTime are naive Pacific wall-clock strings.

    Verified Dec 2026: an item with endTime 11:40:26 showed '1m 4s' remaining at 19:39 UTC (PST = UTC-8).
    zoneinfo handles the PST/PDT switch, so daylight saving is correct automatically.
    """
    if not s:
        return None
    s = s.split(".")[0]
    naive = datetime.fromisoformat(s)
    return naive.replace(tzinfo=PACIFIC).astimezone(timezone.utc)


def to_pacific(dt: datetime) -> datetime:
    return dt.astimezone(PACIFIC)


def hours_until(dt: datetime | None, now: datetime | None = None) -> float | None:
    if dt is None:
        return None
    now = now or utcnow()
    return (dt - now).total_seconds() / 3600.0


def pacific_today() -> str:
    return to_pacific(utcnow()).strftime("%Y-%m-%d")


def days_ago(n: float) -> datetime:
    return utcnow() - timedelta(days=n)
