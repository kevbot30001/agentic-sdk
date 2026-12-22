"""Build an agent's own pages: tabs, a hub widget, and the shared kit.

    ui = ServiceUI("my_agent.ui", tabs=(Tab("latest", "Latest"), Tab("profile", "Profile")))

    @ui.view("latest", needs=("report", "runs"))
    async def latest(ctx):
        return ui.render(ctx, "latest.html", numbers=await store.numbers())

    @ui.widget(needs=("filled_report",))
    async def widget(ctx, size):
        return Widget(ui.render(ctx, "widget.html", size=size), attention=[...])

Pages are HTML fragments. The platform removes scripts, inline styles and anything that
posts outside the service, adds form protection, and shows the rest inside its frame.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from importlib.resources import files
from typing import Any
from urllib.parse import quote, urlencode

from jinja2 import ChoiceLoader, Environment, PackageLoader
from markupsafe import Markup

from ..contracts.ui import (
    UiAttention,
    UiDescription,
    UiDigest,
    UiMarkdown,
    UiMessage,
    UiNeed,
    UiPage,
    UiRequest,
    UiSecret,
    UiStage,
    UiTab,
    UiWidget,
    UiWidgetRequest,
)
from . import format as fmt
from .calendar import run_calendar

Attention = UiAttention
Message = UiMessage
Secret = UiSecret


def Tab(key: str, label: str) -> UiTab:  # noqa: N802 - reads as a type where it is used
    return UiTab(key=key, label=label)


def Stage(key: str, label: str, description: str = "") -> UiStage:  # noqa: N802
    return UiStage(key=key, label=label, description=description)


@dataclass(slots=True)
class Widget:
    html: str
    attention: Iterable[UiAttention] = field(default_factory=tuple)


@dataclass(slots=True)
class Digest:
    lines: Iterable[str]
    save: Iterable[str] = field(default_factory=tuple)


class UiContext:
    """What the platform sent, plus links, local times and saved-state lookups."""

    def __init__(self, request: UiRequest, tab: str, landing: str) -> None:
        self.request = request
        self.tab = tab
        self._landing = landing

    def __getattr__(self, name: str) -> Any:
        if name == "request":  # not initialised yet (copy, pickle)
            raise AttributeError(name)
        return getattr(self.request, name)

    # Links -----------------------------------------------------------------
    def url(self, tab: str | None = None, /, **query: Any) -> str:
        """A page of this service. Unset query values are left out."""
        tab = tab or self.tab
        path = self.service.base + ("" if tab == self._landing else f"/{tab}")
        pairs = [(key.rstrip("_"), str(value)) for key, value in query.items() if value is not None]
        return f"{path}?{urlencode(pairs)}" if pairs else path

    @property
    def here(self) -> str:
        """The page being shown, for a form's ``next`` field."""
        return self.url(**{key: value for key, value in self.query.items() if key != "notice"})

    def post(self, *parts: str) -> str:
        """An address the platform accepts forms at, always inside this service."""
        return "/".join([f"/services/{self.service.id}", *(quote(p, safe="") for p in parts)])

    # Time ------------------------------------------------------------------
    def when(self, value: datetime | None, style: str = "run") -> str:
        return fmt.when(value, self.timezone, self.now, style)

    def ago(self, value: datetime | None) -> str:
        return fmt.ago(value, self.now)

    def days_until(self, value: datetime | None) -> int | None:
        return fmt.days_until(value, self.timezone, self.now)

    # State -----------------------------------------------------------------
    def cfg(self, path: str, default: Any = None) -> Any:
        """A configuration value by dotted path, or ``default``."""
        value: Any = self.config or {}
        for part in path.split("."):
            if not isinstance(value, dict) or value.get(part) is None:
                return default
            value = value[part]
        return value

    def tracked(self, item_id: str) -> Any:
        return next((entry for entry in self.tracking if entry.item_id == item_id), None)

    def config_errors(self, path: str | None = None) -> list[str]:
        """Messages for one field, or for all of them with the field's name in front."""
        found = []
        for error in self.errors:
            name = error.field.removeprefix("config.")
            if path is None:
                found.append(f"{name}: {error.message}")
            elif name == path or name.startswith((path + ".", path + "[")):
                found.append(error.message)
        return found


ViewFunction = Callable[[UiContext], str | Awaitable[str]]
WidgetFunction = Callable[[UiContext, str], Widget | str | Awaitable[Widget | str]]
MarkdownFunction = Callable[[UiContext], str | Awaitable[str]]


DigestFunction = Callable[[UiContext], Digest | Awaitable[Digest]]


async def _result(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class ServiceUI:
    def __init__(
        self,
        package: str,
        *,
        tabs: Iterable[UiTab],
        widget_sizes: Iterable[str] = (),
        stylesheet: str | None = None,
        primary_operation: str | None = None,
        stages: dict[str, Iterable[UiStage]] | None = None,
        secrets: Iterable[UiSecret] = (),
        private_config: Iterable[str] = (),
        message: UiMessage | None = None,
    ) -> None:
        self.tabs = list(tabs)
        self.widget_sizes = list(widget_sizes)
        self.primary_operation = primary_operation
        self.stages = {name: list(steps) for name, steps in (stages or {}).items()}
        self.secrets = list(secrets)
        self.private_config = list(private_config)
        self.message = message
        self.css = files(package).joinpath(stylesheet).read_text("utf-8") if stylesheet else None
        self._views: dict[str, tuple[ViewFunction, list[UiNeed]]] = {}
        self._widget: tuple[WidgetFunction, list[UiNeed]] | None = None
        self._markdown: MarkdownFunction | None = None
        self._digest: DigestFunction | None = None
        self.env = Environment(
            loader=ChoiceLoader(
                [PackageLoader(package, "templates"), PackageLoader("agentic_sdk.ui", "templates")]
            ),
            autoescape=True,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.filters.update(
            number=fmt.number, whole_sentences=fmt.whole_sentences, count=fmt.count
        )
        self.env.globals.update(log_share=fmt.log_share, run_calendar=run_calendar)

    # Registration ----------------------------------------------------------
    def view(self, key: str, *, needs: Iterable[str] = ()) -> Callable[[ViewFunction], Any]:
        if key not in {tab.key for tab in self.tabs}:
            raise ValueError(f"{key!r} is not one of the tabs")

        def register(function: ViewFunction) -> ViewFunction:
            self._views[key] = (function, [UiNeed(need) for need in needs])
            return function

        return register

    def widget(self, *, needs: Iterable[str] = ()) -> Callable[[WidgetFunction], Any]:
        def register(function: WidgetFunction) -> WidgetFunction:
            self._widget = (function, [UiNeed(need) for need in needs])
            return function

        return register

    def markdown(self, function: MarkdownFunction) -> MarkdownFunction:
        self._markdown = function
        return function

    def digest(self, function: DigestFunction) -> DigestFunction:
        """The recap for a chat, made from ``ctx.report``."""
        self._digest = function
        return function

    # Description and rendering ---------------------------------------------
    @property
    def landing(self) -> str:
        return self.tabs[0].key

    @property
    def has_widget(self) -> bool:
        return self._widget is not None

    @property
    def has_markdown(self) -> bool:
        return self._markdown is not None

    @property
    def has_digest(self) -> bool:
        return self._digest is not None

    def has_view(self, key: str) -> bool:
        return key in self._views

    def describe(self) -> UiDescription:
        missing = [tab.key for tab in self.tabs if tab.key not in self._views]
        if missing:
            raise ValueError("tabs without a view: " + ", ".join(missing))
        return UiDescription(
            tabs=self.tabs,
            needs={key: needs for key, (_, needs) in self._views.items()},
            widget_sizes=self.widget_sizes if self._widget else [],
            widget_needs=self._widget[1] if self._widget else [],
            stylesheet_version=(
                hashlib.sha256(self.css.encode()).hexdigest()[:12] if self.css else None
            ),
            markdown=self.has_markdown,
            digest=self.has_digest,
            message=self.message,
            primary_operation=self.primary_operation,
            stages=self.stages,
            secrets=self.secrets,
            private_config=self.private_config,
        )

    def render(self, ctx: UiContext, template: str, **values: Any) -> Markup:
        return Markup(self.env.get_template(template).render(ctx=ctx, **values))

    async def render_view(self, key: str, request: UiRequest) -> UiPage:
        function, _ = self._views[key]
        return UiPage(html=str(await _result(function(UiContext(request, key, self.landing)))))

    async def render_widget(self, request: UiWidgetRequest) -> UiWidget:
        if self._widget is None:
            raise LookupError("this service has no widget")
        context = UiContext(request, self.landing, self.landing)
        made = await _result(self._widget[0](context, request.size))
        if not isinstance(made, Widget):
            made = Widget(str(made))
        return UiWidget(html=str(made.html), attention=list(made.attention))

    async def render_markdown(self, request: UiRequest) -> UiMarkdown:
        if self._markdown is None:
            raise LookupError("this service has no Markdown export")
        context = UiContext(request, self.landing, self.landing)
        return UiMarkdown(markdown=str(await _result(self._markdown(context))))

    async def render_digest(self, request: UiRequest) -> UiDigest:
        if self._digest is None:
            raise LookupError("this service has no digest")
        made = await _result(self._digest(UiContext(request, self.landing, self.landing)))
        return UiDigest(html="\n".join(made.lines), save=list(made.save))


def kit_css() -> str:
    """The shared stylesheet. The platform serves it; agents only use its class names."""
    return files("agentic_sdk.ui").joinpath("kit.css").read_text("utf-8")


__all__ = [
    "Attention",
    "Digest",
    "Message",
    "Secret",
    "ServiceUI",
    "Stage",
    "Tab",
    "UiContext",
    "Widget",
    "kit_css",
]
