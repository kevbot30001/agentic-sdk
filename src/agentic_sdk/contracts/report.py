from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, Field, HttpUrl, model_validator

from .common import REPORT_SCHEMA_VERSION, AgentModel, CollectionWindow


class ReportOutcome(StrEnum):
    NEW_RESULTS = "new_results"
    NO_NEW_RESULTS = "no_new_results"
    PARTIAL = "partial"


class AnalysisLevel(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    METADATA_ONLY = "metadata_only"
    ABSTRACT_ONLY = "abstract_only"
    FULL_TEXT = "full_text"


class SourceFailure(AgentModel):
    source_id: str = Field(min_length=1)
    error: str = Field(min_length=1)
    retryable: bool = False


class SourceCheckpoint(AgentModel):
    source_id: str = Field(min_length=1)
    checkpoint: str = Field(min_length=1)
    advanced: bool = True


class FunnelStage(AgentModel):
    """One step of the selection funnel, for example "New papers in your categories"."""

    label: str = Field(min_length=1, max_length=80)
    count: int = Field(ge=0)
    detail: str | None = Field(default=None, max_length=240)
    key: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]{0,31}$",
        description="Stable machine name (for example 'new', 'shortlisted', 'reported').",
    )


class CoverageInfo(AgentModel):
    """What the run actually examined. Checked includes sources that failed."""

    sources_checked: list[str] = Field(default_factory=list)
    sources_failed: list[SourceFailure] = Field(default_factory=list)
    items_examined: int = Field(default=0, ge=0)
    source_checkpoints: list[SourceCheckpoint] = Field(default_factory=list)
    funnel: list[FunnelStage] = Field(
        default_factory=list,
        description="Ordered selection stages from everything examined to what was reported.",
    )
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent_sources(self) -> CoverageInfo:
        checked = self.sources_checked
        if len(set(checked)) != len(checked):
            raise ValueError("sources_checked must not contain duplicates")
        failed_ids = [failure.source_id for failure in self.sources_failed]
        if len(set(failed_ids)) != len(failed_ids):
            raise ValueError("sources_failed must not contain duplicate source_ids")
        unknown_failed = set(failed_ids) - set(checked)
        if unknown_failed:
            raise ValueError(
                "sources_failed must be a subset of sources_checked: "
                + ", ".join(sorted(unknown_failed))
            )
        checkpoint_ids = [checkpoint.source_id for checkpoint in self.source_checkpoints]
        if len(set(checkpoint_ids)) != len(checkpoint_ids):
            raise ValueError("source_checkpoints must not contain duplicate source_ids")
        unknown_checkpoints = set(checkpoint_ids) - set(checked)
        if unknown_checkpoints:
            raise ValueError(
                "source_checkpoints must refer to checked sources: "
                + ", ".join(sorted(unknown_checkpoints))
            )
        return self


class ItemDates(AgentModel):
    published_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    deadline_at: AwareDatetime | None = None
    other: dict[str, AwareDatetime] = Field(default_factory=dict)


class Evidence(AgentModel):
    kind: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1)
    source_url: HttpUrl | None = None


class ReportItem(AgentModel):
    id: str = Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,159}$",
        description="Stable, service-namespaced ID such as job-scout:greenhouse:123.",
    )
    type: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    title: str = Field(min_length=1)
    source_url: HttpUrl
    dates: ItemDates = Field(default_factory=ItemDates)
    relevance: str = Field(min_length=1, description="Plain-language relevance explanation.")
    priority_stars: int | None = Field(
        default=None,
        ge=1,
        le=5,
        description=(
            "Reading priority for this user's profile, not paper quality or model confidence."
        ),
    )
    evidence: list[Evidence] = Field(default_factory=list)
    analysis_level: AnalysisLevel = AnalysisLevel.NOT_APPLICABLE
    service_fields: dict[str, Any] = Field(default_factory=dict)


class ReportSection(AgentModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    title: str = Field(min_length=1)
    markdown: str = ""
    item_ids: list[str] = Field(default_factory=list)
    collapsed: bool = False


class SourceReference(AgentModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    url: HttpUrl
    retrieved_at: AwareDatetime | None = None


# Values of ``service_fields.pick`` for items shown next to the findings: they are not
# counted, listed in digests, or taken as a sign that a run found something.
EXTRA_PICKS = frozenset({"community", "suggestion", "update", "kit"})


class ReportEnvelope(AgentModel):
    schema_version: str = REPORT_SCHEMA_VERSION
    run_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    outcome: ReportOutcome
    recap: str = Field(min_length=1, max_length=600)
    highlights: list[str] = Field(default_factory=list)
    coverage: CoverageInfo
    sections: list[ReportSection] = Field(default_factory=list)
    items: list[ReportItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    source_references: list[SourceReference] = Field(default_factory=list)
    generated_at: AwareDatetime
    collection_window: CollectionWindow | None = None

    @property
    def findings(self) -> list[ReportItem]:
        """The items chosen for the reader, without the extras."""
        return [i for i in self.items if i.service_fields.get("pick") not in EXTRA_PICKS]

    @model_validator(mode="after")
    def _validate_outcome_and_items(self) -> ReportEnvelope:
        item_ids = [item.id for item in self.items]
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("item ids must be unique within a report")
        section_ids = [section.id for section in self.sections]
        if len(set(section_ids)) != len(section_ids):
            raise ValueError("section ids must be unique within a report")
        known_items = set(item_ids)
        for section in self.sections:
            unknown = set(section.item_ids) - known_items
            if unknown:
                raise ValueError(
                    f"section {section.id!r} references unknown item ids: "
                    + ", ".join(sorted(unknown))
                )

        for item in self.items:
            if item.type == "paper" and item.analysis_level == AnalysisLevel.NOT_APPLICABLE:
                raise ValueError(
                    f"paper item {item.id!r} must declare analysis_level "
                    "(for example 'abstract_only' or 'full_text')"
                )

        failed = bool(self.coverage.sources_failed)
        warned = bool(self.warnings)
        if self.outcome == ReportOutcome.NEW_RESULTS:
            if not self.items:
                raise ValueError("outcome 'new_results' requires at least one item")
            if failed or warned:
                raise ValueError(
                    "outcome 'new_results' requires complete coverage and no warnings; "
                    "use 'partial' instead"
                )
        elif self.outcome == ReportOutcome.NO_NEW_RESULTS:
            if self.items:
                raise ValueError("outcome 'no_new_results' must not include items")
            if failed or warned:
                raise ValueError(
                    "outcome 'no_new_results' requires complete coverage and no warnings; "
                    "use 'partial' instead"
                )
        elif self.outcome == ReportOutcome.PARTIAL and not (failed or warned):
            raise ValueError("outcome 'partial' requires a failed source or a warning")
        return self


def report_json_schema() -> dict[str, Any]:
    return ReportEnvelope.model_json_schema()
