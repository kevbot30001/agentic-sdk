from __future__ import annotations

from datetime import UTC, timedelta

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from agentic_sdk import (
    AnalysisLevel,
    CoverageInfo,
    Evidence,
    ReportEnvelope,
    ReportItem,
    ReportOutcome,
    ReportSection,
    RunState,
    SourceFailure,
    ensure_transition,
    is_terminal,
    report_json_schema,
    utcnow,
)

NOW = utcnow()


def make_item(**overrides):
    data = {
        "id": "dummy:item-1",
        "type": "example",
        "title": "Example item",
        "source_url": "https://example.com/item-1",
        "relevance": "It matches the example criteria.",
        "evidence": [Evidence(kind="example", text="Supporting text")],
        "analysis_level": AnalysisLevel.NOT_APPLICABLE,
    }
    data.update(overrides)
    return ReportItem.model_validate(data)


def make_report(**overrides):
    data = {
        "schema_version": "1.0",
        "run_id": "run-1",
        "title": "Example report",
        "outcome": ReportOutcome.NEW_RESULTS,
        "recap": "One new example item was found.",
        "highlights": ["New example item"],
        "coverage": CoverageInfo(sources_checked=["source-a"], items_examined=1),
        "sections": [
            ReportSection(
                id="items",
                title="Items",
                item_ids=["dummy:item-1"],
            )
        ],
        "items": [make_item()],
        "warnings": [],
        "generated_at": NOW,
    }
    data.update(overrides)
    return data


def test_new_results_report_validates_against_exported_json_schema():
    report = ReportEnvelope.model_validate(make_report())
    assert report.outcome == ReportOutcome.NEW_RESULTS
    Draft202012Validator(report_json_schema()).validate(report.model_dump(mode="json"))


def test_no_new_results_accepts_empty_clean_report():
    data = make_report(
        outcome=ReportOutcome.NO_NEW_RESULTS,
        recap="Nothing new was found.",
        items=[],
        sections=[],
        coverage=CoverageInfo(sources_checked=["source-a"], items_examined=4),
    )
    report = ReportEnvelope.model_validate(data)
    assert report.items == []


def test_no_new_results_rejects_failed_sources_masquerading_as_empty():
    data = make_report(
        outcome=ReportOutcome.NO_NEW_RESULTS,
        items=[],
        sections=[],
        coverage=CoverageInfo(
            sources_checked=["source-a"],
            sources_failed=[SourceFailure(source_id="source-a", error="timeout")],
            items_examined=0,
        ),
    )
    with pytest.raises(ValidationError):
        ReportEnvelope.model_validate(data)


def test_partial_requires_a_reason():
    with pytest.raises(ValidationError):
        ReportEnvelope.model_validate(make_report(outcome=ReportOutcome.PARTIAL, warnings=[]))

    partial = ReportEnvelope.model_validate(
        make_report(outcome=ReportOutcome.PARTIAL, warnings=["Only one source was available."])
    )
    assert partial.outcome == ReportOutcome.PARTIAL


def test_paper_items_must_declare_analysis_level():
    with pytest.raises(ValidationError):
        ReportEnvelope.model_validate(
            make_report(
                items=[make_item(id="research:paper-1", type="paper")],
                sections=[],
            )
        )

    abstract_only = ReportEnvelope.model_validate(
        make_report(
            items=[
                make_item(
                    id="research:paper-1",
                    type="paper",
                    analysis_level=AnalysisLevel.ABSTRACT_ONLY,
                )
            ],
            sections=[],
        )
    )
    assert abstract_only.items[0].analysis_level == AnalysisLevel.ABSTRACT_ONLY


def test_reading_priority_is_an_optional_bounded_star_rating():
    assert make_item(priority_stars=5).priority_stars == 5
    assert make_item().priority_stars is None
    for invalid in (0, 6):
        with pytest.raises(ValidationError):
            make_item(priority_stars=invalid)


def test_failed_and_checkpoint_sources_must_be_checked():
    with pytest.raises(ValidationError):
        CoverageInfo(
            sources_checked=["source-a"],
            sources_failed=[SourceFailure(source_id="source-b", error="boom")],
        )


def test_sections_cannot_reference_unknown_items():
    with pytest.raises(ValidationError):
        ReportEnvelope.model_validate(
            make_report(sections=[ReportSection(id="items", title="Items", item_ids=["missing"])])
        )


def test_collection_window_must_be_positive():
    with pytest.raises(ValidationError):
        ReportEnvelope.model_validate(
            make_report(
                collection_window={
                    "start": NOW.isoformat(),
                    "end": (NOW - timedelta(minutes=1)).isoformat(),
                }
            )
        )


def test_run_state_machine_transitions():
    ensure_transition(RunState.QUEUED, RunState.RUNNING)
    ensure_transition(RunState.RUNNING, RunState.RETRYING)
    ensure_transition(RunState.RETRYING, RunState.RUNNING)
    ensure_transition(RunState.RUNNING, RunState.SUCCEEDED)
    with pytest.raises(ValueError):
        ensure_transition(RunState.SUCCEEDED, RunState.RUNNING)
    assert is_terminal(RunState.SUCCEEDED)
    assert is_terminal(RunState.CANCELLED)
    assert not is_terminal(RunState.RUNNING)
    assert NOW.tzinfo == UTC
