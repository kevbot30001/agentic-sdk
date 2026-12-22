"""The default workspace: what a service gets when it has no pages of its own.

The platform runs this in-process, so it also stands in for an agent that is down.
"""

from __future__ import annotations

from . import Digest, ServiceUI, Tab, UiContext
from .digest import coverage_line, esc, funnel_count, heading, link, short

ui = ServiceUI(
    "agentic_sdk.ui",
    tabs=(Tab("latest", "Latest"), Tab("history", "History"), Tab("profile", "Profile")),
    widget_sizes=("s", "m", "l"),
)


@ui.view("latest", needs=("report", "runs"))
def latest(ctx: UiContext) -> str:
    return ui.render(ctx, "default/latest.html")


@ui.view("history", needs=("runs",))
def history(ctx: UiContext) -> str:
    return ui.render(ctx, "default/history.html")


@ui.view("profile", needs=("config",))
def profile(ctx: UiContext) -> str:
    return ui.render(ctx, "default/profile.html")


@ui.widget(needs=("filled_report", "runs"))
def widget(ctx: UiContext, size: str) -> str:
    report = ctx.filled_report
    main = report.envelope.findings if report else []
    shown = main[: {"s": 1, "m": 3, "l": 6}[size]]
    return ui.render(ctx, "default/widget.html", report=report, items=main, shown=shown)


@ui.digest
def digest(ctx: UiContext) -> Digest:
    report = ctx.report.envelope
    found = report.findings
    lines = [heading(report)]
    if found:
        examined = funnel_count(report, "new")
        lines += [f"{len(found)} new" + (f" out of {examined:,}" if examined else ""), ""]
        for index, item in enumerate(found[:3], start=1):
            lines.append(f"{index}. {link(item.source_url, short(item.title, 60))}")
        if len(found) > 3:
            lines.append(f"+{len(found) - 3} more")
    else:
        lines.append(esc(short(report.recap, 180)))
    gap = coverage_line(report)
    if gap:
        lines += ["", gap]
    return Digest(lines, save=[item.id for item in found[:3]])
