"""Building blocks for the short recap a service sends to Telegram.

Lines of text with the few tags Telegram knows (``<b>``, ``<i>``, ``<a>``, ``<code>``).
Titles are fetched text: pass them through ``esc`` or ``link``, never into markup directly.
"""

from __future__ import annotations

import html
from collections.abc import Mapping
from typing import Any

from ..contracts.report import ReportEnvelope, ReportOutcome


def esc(text: Any) -> str:
    return html.escape(str(text), quote=False)


def short(text: Any, limit: int) -> str:
    """One line of at most ``limit`` characters, cut at a word boundary."""
    line = " ".join(str(text).split())
    if len(line) <= limit:
        return line
    return line[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:—–-") + "…"


def link(url: Any, label: str) -> str:
    return f'<a href="{html.escape(str(url), quote=True)}">{esc(label)}</a>'


def heading(report: ReportEnvelope) -> str:
    """ "Audio research — Dec 18" as a bold name and a date."""
    name, _, when = short(report.title, 80).partition(" — ")
    return f"<b>{esc(name)}</b>" + (f" · {esc(when)}" if when else "")


def funnel_count(report: ReportEnvelope, key: str) -> int:
    """How many items reached this stage; everything examined when there is no such stage."""
    stages = report.coverage.funnel
    counted = next((stage.count for stage in stages if stage.key == key), None)
    return counted or report.coverage.items_examined


def coverage_line(
    report: ReportEnvelope, names: Mapping[str, str] | None = None, rest: str = "partial results"
) -> str | None:
    """What the run could not read, in one line; None when it read everything.

    ``names`` gives sources a readable name, ``rest`` says what the report still holds.
    """
    failures = report.coverage.sources_failed
    if not failures:
        partial = report.outcome == ReportOutcome.PARTIAL or report.warnings
        return "⚠ Coverage incomplete, see the full report" if partial else None
    names = names or {}
    failed = [failure.source_id for failure in failures]
    others = [source for source in report.coverage.sources_checked if source not in failed]
    line = f"⚠ {' and '.join(names.get(source, source) for source in failed)} unreachable"
    if others or report.items:
        line += f": {rest}"
    if any(failure.retryable for failure in failures):
        line += ", retried next run"
    return esc(line)
