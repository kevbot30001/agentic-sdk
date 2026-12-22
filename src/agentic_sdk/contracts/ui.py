"""The optional UI contract: how an agent describes and renders its own pages.

An agent never talks to the browser. The platform collects what it stores for one
service (reports, ratings, tracked items, configuration), sends it with
``POST /v1/ui/view/{view}`` and receives an HTML fragment. It cleans that fragment
(scripts, inline styles, foreign forms are removed) and shows it inside its own frame.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, Field, model_validator

from .common import AgentModel, FieldError
from .report import FunnelStage, ReportEnvelope

VIEW_KEY = r"^[a-z][a-z0-9-]{0,31}$"
WidgetSize = Literal["s", "m", "l"]


class UiNeed(StrEnum):
    """What the platform should send along with a page request."""

    REPORT = "report"  # the full report of ?run=…, or of the newest primary run
    FILLED_REPORT = "filled_report"  # the newest primary report that has items
    RUNS = "runs"  # one line per run that produced a report, newest first
    SAVED = "saved"  # saved and rated items with their data
    TRACKING = "tracking"  # tracked items with their data
    CONFIG = "config"  # the current configuration


class UiTab(AgentModel):
    key: str = Field(pattern=VIEW_KEY)
    label: str = Field(min_length=1, max_length=32)


class UiStage(AgentModel):
    """A step of a run, matched with the ``step`` that ``report_progress`` sends."""

    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=200)


class UiSecret(AgentModel):
    """An optional key the platform's Connections page can store for this agent.

    ``name`` is a file name inside the agent's own secrets directory; an agent cannot
    ask for a file anywhere else.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    label: str = Field(min_length=1, max_length=80)
    help: str = Field(default="", max_length=300)
    url: str | None = Field(default=None, max_length=300, pattern=r"^https://")


class UiMessage(AgentModel):
    """What a plain message to the service's bot does, e.g. analyze the link in it."""

    operation: str
    link_field: str = Field(default="url", description="Input that takes a link.")
    text_field: str = Field(default="text", description="Input that takes a long text.")
    min_text: int = Field(default=200, ge=1, description="Shorter text without a link is help.")
    max_text: int = Field(default=40_000, ge=1)
    help: str = Field(min_length=1, max_length=300, description="Shown when neither fits.")
    started: str = Field(default="Working on it.", min_length=1, max_length=300)


class UiDescription(AgentModel):
    tabs: list[UiTab] = Field(min_length=1, max_length=8)
    needs: dict[str, list[UiNeed]] = Field(
        default_factory=dict, description="View key -> data the platform must send."
    )
    widget_sizes: list[WidgetSize] = Field(default_factory=list)
    widget_needs: list[UiNeed] = Field(default_factory=list)
    stylesheet_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{8,64}$")
    markdown: bool = False
    digest: bool = False
    message: UiMessage | None = None
    primary_operation: str | None = None
    stages: dict[str, list[UiStage]] = Field(
        default_factory=dict, description="Operation -> the steps of a run, in order."
    )
    secrets: list[UiSecret] = Field(default_factory=list, max_length=10)
    private_config: list[str] = Field(
        default_factory=list,
        description="Dotted config paths kept out of the YAML editor, e.g. profile.resume.",
    )

    @model_validator(mode="after")
    def _tabs_are_unique(self) -> UiDescription:
        keys = [tab.key for tab in self.tabs]
        if len(set(keys)) != len(keys):
            raise ValueError("tab keys must be unique")
        return self


class UiSchedule(AgentModel):
    id: str
    text: str = Field(description="For example 'Weekdays at 10:00, Asia/Singapore'.")
    paused: bool = False
    next_at: AwareDatetime | None = None


class UiService(AgentModel):
    id: str
    display_name: str
    agent_type: str
    base: str = Field(description="Path of the service's workspace, e.g. /s/job-scout-ai.")
    config_revision: int = 0
    running: bool = False
    schedules: list[UiSchedule] = Field(default_factory=list)
    peers: list[str] = Field(
        default_factory=list, description="Names of other services of the same agent type."
    )


class UiReport(AgentModel):
    id: str
    run_id: str
    operation: str
    started_at: AwareDatetime
    hidden: bool = False
    envelope: ReportEnvelope


class UiRun(AgentModel):
    """One run that produced a report. The run is the unit; a day can hold several."""

    report_id: str
    run_id: str
    operation: str
    started_at: AwareDatetime
    title: str
    outcome: str
    items: int = 0
    picks: dict[str, int] = Field(
        default_factory=dict, description="Item count per service_fields.pick ('' when unset)."
    )
    funnel: list[FunnelStage] = Field(default_factory=list)
    sources_failed: list[str] = Field(default_factory=list)
    hidden: bool = False


class UiFeedback(AgentModel):
    saved: bool = False
    rating: Literal["neutral", "relevant", "not_relevant"] = "neutral"


class UiSavedItem(UiFeedback):
    item_id: str
    title: str
    source_url: str
    run_id: str | None = None
    updated_at: AwareDatetime
    data: dict[str, Any] = Field(default_factory=dict, description="The stored report item.")


class UiTrackedItem(AgentModel):
    item_id: str
    title: str
    source_url: str
    run_id: str | None = None
    status: str
    status_since: AwareDatetime
    note: str | None = None
    deadline_at: AwareDatetime | None = Field(
        default=None, description="Set by the reader, or else the posting's own deadline."
    )
    own_deadline: bool = False
    data: dict[str, Any] = Field(default_factory=dict)


class UiRequest(AgentModel):
    service: UiService
    now: AwareDatetime
    timezone: str = "UTC"
    query: dict[str, str] = Field(default_factory=dict)
    report: UiReport | None = None
    filled_report: UiReport | None = None
    runs: list[UiRun] = Field(default_factory=list)
    hidden_runs: int = 0
    saved: list[UiSavedItem] = Field(default_factory=list)
    tracking: list[UiTrackedItem] = Field(default_factory=list)
    feedback: dict[str, UiFeedback] = Field(default_factory=dict)
    config: dict[str, Any] | None = None
    errors: list[FieldError] = Field(
        default_factory=list, description="Set when a profile the reader sent was rejected."
    )


class UiWidgetRequest(UiRequest):
    size: WidgetSize = "m"


class UiPage(AgentModel):
    html: str = Field(max_length=4_000_000)


class UiAttention(AgentModel):
    """One line for the hub's "Needs you" list."""

    text: str = Field(min_length=1, max_length=200)
    detail: str = Field(default="", max_length=300)
    link: str = Field(default="Open", min_length=1, max_length=40)
    tab: str | None = Field(default=None, description="Tab to open; the landing tab when unset.")
    query: dict[str, str] = Field(default_factory=dict)


class UiWidget(UiPage):
    attention: list[UiAttention] = Field(default_factory=list, max_length=10)


class UiDigest(AgentModel):
    """A recap for a chat. The platform cleans the HTML and adds the buttons."""

    html: str = Field(min_length=1, max_length=4000)
    save: list[str] = Field(
        default_factory=list,
        max_length=8,
        description="Items that get a numbered Save button, in the order the recap lists them.",
    )


class UiMarkdown(AgentModel):
    markdown: str = Field(max_length=4_000_000)
