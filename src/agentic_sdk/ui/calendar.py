"""Data for the run picker: ← [Tue, Dec 22 · 10:00] → with a calendar to jump around.

The run is the unit. The calendar only helps to find one: days with runs are marked,
a day with a single run opens it, and a day with several lists them.
"""

from __future__ import annotations

import calendar as _calendar
from datetime import date
from typing import TYPE_CHECKING, Any

from . import format as fmt

if TYPE_CHECKING:
    from ..contracts.ui import UiRun
    from . import UiContext


def _month(value: str | None) -> date | None:
    try:
        return date.fromisoformat(f"{value}-01") if value else None
    except ValueError:
        return None


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def run_calendar(ctx: UiContext, runs: list[UiRun], current_run_id: str | None) -> dict[str, Any]:
    """``runs`` newest first. The state lives in the query: ?run=, ?cal=YYYY-MM, ?day=."""
    tz = fmt.zone(ctx.timezone)
    today = ctx.now.astimezone(tz).date()
    days: dict[date, list[UiRun]] = {}
    for run in runs:
        days.setdefault(run.started_at.astimezone(tz).date(), []).append(run)
    index = next((i for i, run in enumerate(runs) if run.run_id == current_run_id), None)
    current = runs[index] if index is not None else None
    current_day = current.started_at.astimezone(tz).date() if current else today

    chosen = _day(ctx.query.get("day"))
    month = _month(ctx.query.get("cal")) or (chosen or current_day).replace(day=1)
    is_open = "cal" in ctx.query or "day" in ctx.query
    selected = chosen or (current_day if current_day.replace(day=1) == month else None)

    def month_link(step: int) -> str | None:
        found = [d.replace(day=1) for d in days if (d.replace(day=1) - month).days * step > 0]
        if not found:
            return None
        target = min(found, key=lambda d: abs((d - month).days))
        return ctx.url(run=current_run_id, cal=f"{target:%Y-%m}")

    cells = []
    for number in range(1, _calendar.monthrange(month.year, month.month)[1] + 1):
        day = month.replace(day=number)
        found = days.get(day, [])
        runs_text = fmt.count(len(found), "run") if found else "no run"
        href = None
        if len(found) == 1:
            href = ctx.url(run=found[0].run_id)
        elif found:
            href = ctx.url(run=current_run_id, day=day.isoformat())
        cells.append(
            {
                "number": number,
                "runs": len(found),
                "href": href,
                "selected": day == selected,
                "label": f"{fmt.day_text(day)}, {runs_text}",
            }
        )
    return {
        "open": is_open,
        "current": current,
        "older": runs[index + 1] if index is not None and index + 1 < len(runs) else None,
        "newer": runs[index - 1] if index else None,
        "latest": runs[0] if index else None,
        "month": f"{month:%B %Y}",
        "first_column": month.weekday() + 1,
        "cells": cells,
        "earlier": month_link(-1),
        "later": month_link(1),
        "day": fmt.day_text(selected, today, weekday=True) if selected else None,
        "day_runs": days.get(selected, []) if selected else [],
    }
