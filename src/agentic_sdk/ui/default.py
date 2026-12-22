"""The default workspace: what a service gets when it has no pages of its own.

The platform runs this in-process, so it also stands in for an agent that is down.
"""

from __future__ import annotations

from . import ServiceUI, Tab, UiContext

SECONDARY_PICKS = frozenset({"community", "suggestion", "update"})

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
    items = report.envelope.items if report else []
    main = [i for i in items if i.service_fields.get("pick") not in SECONDARY_PICKS]
    shown = main[: {"s": 1, "m": 3, "l": 6}[size]]
    return ui.render(ctx, "default/widget.html", report=report, items=main, shown=shown)
