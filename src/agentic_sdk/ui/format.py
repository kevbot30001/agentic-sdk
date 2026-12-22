"""Text formatting shared by every service page and by the platform's own pages."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ValueError, KeyError, ZoneInfoNotFoundError):
        return ZoneInfo("UTC")


def day_text(value: date, now: date | None = None, *, weekday: bool = False) -> str:
    """'Dec 22', 'Tue, Dec 22', with the year only when it is not the current one."""
    text = f"{value:%b} {value.day}"
    if weekday:
        text = f"{value:%a}, {text}"
    return text if now is None or value.year == now.year else f"{text}, {value.year}"


def when(value: datetime | None, tz: str, now: datetime, style: str = "run") -> str:
    """Local text for a moment.

    ``run``: 'Today 10:00' or 'Dec 20 04:05' (how a run is named). ``long``: 'Tue, Dec 22 ·
    10:00'. ``date``: 'Dec 22'. ``time``: '10:00'.
    ``iso``: '2026-12-22', the value of a date input.
    """
    if value is None:
        return "—"
    local = value.astimezone(zone(tz))
    today = now.astimezone(zone(tz)).date()
    if style == "time":
        return f"{local:%H:%M}"
    if style == "iso":
        return local.date().isoformat()
    if style == "date":
        return day_text(local.date(), today)
    if style == "long":
        return f"{day_text(local.date(), today, weekday=True)} · {local:%H:%M}"
    day = "Today" if local.date() == today else day_text(local.date(), today)
    return f"{day} {local:%H:%M}"


def ago(value: datetime | None, now: datetime | None = None) -> str:
    if value is None:
        return "never"
    seconds = (value - (now or datetime.now(UTC))).total_seconds()
    future, seconds = seconds > 0, abs(seconds)
    if seconds < 60:
        text = "less than a minute"
    else:
        for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
            if seconds >= size:
                count = round(seconds / size)
                text = f"{count} {name}{'' if count == 1 else 's'}"
                break
    return f"in {text}" if future else f"{text} ago"


def days_until(value: datetime | None, tz: str, now: datetime) -> int | None:
    """Whole days from today to ``value``'s date in ``tz``; negative when past."""
    if value is None:
        return None
    return (value.astimezone(zone(tz)).date() - now.astimezone(zone(tz)).date()).days


def number(value: int | None) -> str:
    return "—" if value is None else f"{value:,}"


def count(value: int, singular: str, plural: str | None = None) -> str:
    return f"{value:,} {singular if value == 1 else plural or singular + 's'}"


def log_share(value: int | None, top: int | None) -> int:
    """Bar width in steps of 5% on a log scale, so 6 of 10,000 is still visible."""
    if not value or not top or value <= 0 or top <= 0:
        return 0
    share = 1.0 if value >= top else math.log10(value + 1) / math.log10(top + 1)
    return max(5, round(share * 20) * 5)


def whole_sentences(text: str | None) -> str:
    """Drop a trailing sentence that was cut off ("… and is a full-time role, not…")."""
    value = str(text or "").strip()
    if not value.endswith("…"):
        return value
    cut = max(value.rfind(mark) for mark in (". ", "! ", "? "))
    return value[: cut + 1] if cut > len(value) // 3 else value
