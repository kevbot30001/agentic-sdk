from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from agentic_sdk.contracts import (
    CoverageInfo,
    Manifest,
    ReportEnvelope,
    ReportItem,
    SourceFailure,
    UiFeedback,
    UiReport,
    UiRequest,
    UiRun,
    UiSchedule,
    UiService,
    UiWidgetRequest,
)
from agentic_sdk.contracts.common import FieldError
from agentic_sdk.demo import dummy_agent
from agentic_sdk.ui import Attention, Message, ServiceUI, Tab, UiContext, Widget, kit_css
from agentic_sdk.ui import format as fmt
from agentic_sdk.ui.calendar import run_calendar
from agentic_sdk.ui.default import ui as default_ui
from agentic_sdk.wrapper import AgentSpec, create_app

NOW = datetime(2026, 12, 22, 6, 20, tzinfo=UTC)  # 14:20 in Singapore
SERVICE = UiService(id="demo-one", display_name="Demo <one>", agent_type="demo", base="/s/demo-one")


def run(run_id: str, at: datetime, items: int = 1, **extra) -> UiRun:
    return UiRun(
        report_id="r-" + run_id,
        run_id=run_id,
        operation="collect",
        started_at=at,
        title="Report",
        outcome="new_results" if items else "no_new_results",
        items=items,
        **extra,
    )


def request(**extra) -> UiRequest:
    return UiRequest(**{"service": SERVICE, "now": NOW, "timezone": "Asia/Singapore", **extra})


def context(tab: str = "latest", **extra) -> UiContext:
    return UiContext(request(**extra), tab, "latest")


def demo_ui() -> ServiceUI:
    ui = ServiceUI("ui_demo", tabs=(Tab("numbers", "Numbers"),), stylesheet="ui.css")

    @ui.view("numbers", needs=("runs",))
    async def numbers(ctx):
        return ui.render(ctx, "numbers.html", title="<script>x</script>")

    @ui.widget(needs=("filled_report",))
    async def widget(ctx, size):
        return Widget(f"<p>{size}</p>", attention=[Attention(text="Look here", tab="numbers")])

    ui.widget_sizes = ["m"]
    return ui


def test_an_agent_with_pages_describes_and_serves_them(tmp_path):
    spec = AgentSpec(
        service_id="demo",
        implementation_version="1",
        config_schema={"type": "object"},
        supported_operations=["collect"],
        operation_input_schemas={"collect": {"type": "object"}},
        ui=demo_ui(),
    )
    app = create_app(
        spec,
        dummy_agent.dummy_handler,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'runs.db'}",
    )
    with TestClient(app) as client:
        manifest = Manifest.model_validate(client.get("/v1/manifest").json())
        assert manifest.ui is not None
        assert [tab.key for tab in manifest.ui.tabs] == ["numbers"]
        assert manifest.ui.needs == {"numbers": ["runs"]}
        assert manifest.ui.stylesheet_version

        body = request().model_dump(mode="json")
        page = client.post("/v1/ui/view/numbers", json=body).json()["html"]
        assert "&lt;script&gt;" in page and "<script>" not in page  # autoescaped
        assert "Demo &lt;one&gt;" in page
        assert 'class="v7"' in page  # the kit is available to the agent's templates

        assert client.post("/v1/ui/view/nope", json=body).status_code == 404
        assert client.post("/v1/ui/markdown", json=body).status_code == 404
        assert ".demo" in client.get("/v1/ui/stylesheet").text

        widget = client.post("/v1/ui/widget", json={**body, "size": "m"}).json()
        assert widget["html"] == "<p>m</p>"
        assert widget["attention"][0]["text"] == "Look here"


def test_pages_are_optional_and_older_manifests_stay_valid():
    manifest = dummy_agent.spec.manifest()
    assert manifest.ui is None
    stored = manifest.model_dump(mode="json")
    stored.pop("ui")
    assert Manifest.model_validate(stored).ui is None


def test_a_tab_without_a_view_is_refused_at_startup():
    ui = ServiceUI("ui_demo", tabs=(Tab("numbers", "Numbers"),))
    with pytest.raises(ValueError, match="numbers"):
        ui.describe()
    with pytest.raises(ValueError, match="other"):
        ui.view("other")


def test_links_stay_inside_the_service():
    ctx = context(tab="history", query={"run": "a b", "notice": "Saved"})
    assert ctx.url("latest") == "/s/demo-one"
    assert ctx.url("latest", run="a b", item=None) == "/s/demo-one?run=a+b"
    assert ctx.url("history", as_="yaml") == "/s/demo-one/history?as=yaml"
    assert ctx.here == "/s/demo-one/history?run=a+b"
    assert ctx.post("items", "x:1/../y", "feedback") == (
        "/services/demo-one/items/x%3A1%2F..%2Fy/feedback"
    )


def test_the_run_is_the_unit_and_days_only_help_to_find_one():
    monday = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    runs = [
        run("today", datetime(2026, 12, 22, 2, 0, tzinfo=UTC)),
        run("late", monday + timedelta(hours=6, minutes=40), 0),
        run("early", monday),
        # 23:30 UTC on Nov 30 is already Dec 1 in Singapore.
        run("edge", datetime(2026, 11, 30, 23, 30, tzinfo=UTC)),
        run("autumn", datetime(2026, 10, 5, 2, 0, tzinfo=UTC)),
    ]
    c = run_calendar(context(query={"run": "late"}), runs, "late")
    assert not c["open"]
    assert (c["older"].run_id, c["newer"].run_id, c["latest"].run_id) == (
        "early",
        "today",
        "today",
    )
    cells = {cell["number"]: cell for cell in c["cells"]}
    assert len(cells) == 31 and c["first_column"] == 2  # Dec 1, 2026 is a Tuesday
    assert cells[1]["runs"] == 1 and cells[1]["href"] == "/s/demo-one?run=edge"
    assert cells[21]["runs"] == 2 and cells[21]["href"] == "/s/demo-one?run=late&day=2026-12-21"
    assert cells[21]["selected"] and cells[22]["href"] == "/s/demo-one?run=today"
    assert cells[5]["href"] is None
    assert [r.run_id for r in c["day_runs"]] == ["late", "early"]
    # November has no run in local time, so the arrow skips to October.
    assert c["earlier"] == "/s/demo-one?run=late&cal=2026-10" and c["later"] is None

    october = run_calendar(context(query={"run": "late", "cal": "2026-10"}), runs, "late")
    assert october["open"] and october["month"] == "October 2026"
    assert october["later"] == "/s/demo-one?run=late&cal=2026-12"
    assert run_calendar(context(query={"cal": "bad"}), runs, "late")["month"] == "December 2026"
    assert run_calendar(context(), [], None)["current"] is None


def test_dates_are_local_and_name_the_year_only_when_needed():
    def show(value, style="run"):
        return fmt.when(value, "Asia/Singapore", NOW, style)

    assert show(datetime(2026, 12, 22, 2, 0, tzinfo=UTC)) == "Today 10:00"
    assert show(datetime(2026, 12, 19, 20, 5, tzinfo=UTC)) == "Dec 20 04:05"
    assert show(datetime(2026, 12, 22, 2, 0, tzinfo=UTC), "long") == "Tue, Dec 22 · 10:00"
    assert show(datetime(2025, 12, 1, 2, 0, tzinfo=UTC), "date") == "Dec 1, 2025"
    assert fmt.when(NOW, "Not/AZone", NOW, "time") == "06:20"
    assert fmt.days_until(datetime(2026, 12, 23, 17, tzinfo=UTC), "Asia/Singapore", NOW) == 2
    assert fmt.ago(NOW - timedelta(hours=3), NOW) == "3 hours ago"
    assert fmt.log_share(6, 7212) % 5 == 0 and fmt.log_share(1, 100000) == 5


def _report(items: bool = True) -> UiReport:
    envelope = asyncio.run(_dummy(items))
    return UiReport(
        id="r-one", run_id="one", operation="collect", started_at=NOW, envelope=envelope
    )


async def _dummy(items: bool):
    class Context:
        config = {"outcome": "new_results" if items else "no_new_results"}
        operation_input: dict = {}
        run_id = instance_id = operation = "x"
        attempt = 1
        collection_window = None

        async def report_progress(self, *_):
            return True

    return await dummy_agent.dummy_handler(Context())


def test_the_default_workspace_covers_an_agent_without_pages():
    async def page(view, **extra):
        return (await default_ui.render_view(view, request(**extra))).html

    report = _report()
    runs = [run("one", NOW), run("zero", NOW - timedelta(days=1), 0, hidden=True)]
    item = report.envelope.items[0].id
    latest = asyncio.run(
        page("latest", report=report, runs=runs, feedback={item: UiFeedback(saved=True)})
    )
    assert "example item" in latest and "Tue, Dec 22 · 14:20" in latest
    assert 'name="saved" value="0" aria-pressed="true"' in latest
    assert 'action="/services/demo-one/items/dummy-agent%3Aexample-item/feedback"' in latest
    assert "/reports/r-one.md" in latest
    assert "style=" not in latest and "<script" not in latest

    assert "No report yet" in asyncio.run(page("latest"))
    assert "Nothing new in this run" in asyncio.run(
        page("latest", report=_report(False), runs=runs)
    )
    history = asyncio.run(page("history", runs=runs, hidden_runs=1))
    assert "Show 1 hidden" in history and "reports/r-zero/restore" in history
    service = SERVICE.model_copy(
        update={"schedules": [UiSchedule(id="s", text="Every day at 09:00", paused=True)]}
    )
    profile = asyncio.run(
        page("profile", service=service, config={"profile": {"topics": ["graphs"], "note": None}})
    )
    assert "graphs" in profile and "paused" in profile and "as=yaml" in profile
    for size in ("s", "m", "l"):
        body = {**request(filled_report=report, runs=runs).model_dump(), "size": size}
        made = asyncio.run(default_ui.render_widget(UiWidgetRequest(**body)))
        assert "example item" in made.html


def test_profile_fields_show_values_and_what_was_wrong():
    ui = demo_ui()
    ctx = context(
        config={"profile": {"topics": ["a", "<b>"]}, "ranking": {"min": 4}},
        errors=[FieldError(field="config.profile.topics[1]", message="too odd")],
    )
    template = ui.env.from_string(
        '{% import "kit.html" as k %}{{ k.form_start(ctx) }}'
        '{{ k.lines(ctx, "profile.topics", "Topics") }}'
        '{{ k.range(ctx, "ranking.min", "Lowest", 6) }}'
        '{{ k.check(ctx, "ranking.on", "On", false) }}{{ k.form_end() }}'
    )
    html = template.render(ctx=ctx)
    assert "a\n&lt;b&gt;</textarea>" in html
    assert "too odd" in html and "Not saved." in html
    assert "<output>4</output>" in html
    assert html.index('type="hidden" name="ranking.on"') < html.index('type="checkbox"')
    assert " checked" not in html


def test_every_dropdown_has_room_for_its_arrow():
    css = kit_css()
    block = css.split("\nselect {", 1)[1].split("}", 1)[0]
    assert "appearance: none" in block and "padding: 0 32px 0 12px" in block
    assert "var(--chevron) no-repeat right 12px center" in block


def report(items: int = 0, **extra) -> UiReport:
    fields = {
        "run_id": "run-1",
        "title": "Demo — Dec 22",
        "outcome": "new_results" if items else "no_new_results",
        "recap": "Nothing new today.",
        "coverage": CoverageInfo(sources_checked=["feed"], items_examined=1200),
        "generated_at": NOW,
        "items": [
            ReportItem(
                id=f"demo:{n}",
                type="post",
                title=f"Post <{n}> & more",
                source_url=f"https://example.test/{n}",
                relevance="Because.",
            )
            for n in range(1, items + 1)
        ],
    }
    return UiReport(
        id="r-1",
        run_id="run-1",
        operation="collect",
        started_at=NOW,
        envelope=ReportEnvelope(**{**fields, **extra}),
    )


def digest_of(found: UiReport):
    return asyncio.run(default_ui.render_digest(request(report=found)))


def test_the_default_digest_lists_three_items_and_escapes_fetched_titles():
    made = digest_of(report(5))
    assert made.html.split("\n") == [
        "<b>Demo</b> · Dec 22",
        "5 new out of 1,200",
        "",
        *(
            f'{n}. <a href="https://example.test/{n}">Post &lt;{n}&gt; &amp; more</a>'
            for n in (1, 2, 3)
        ),
        "+2 more",
    ]
    assert made.save == ["demo:1", "demo:2", "demo:3"]  # numbered like the lines


def test_the_default_digest_of_a_quiet_or_incomplete_run():
    assert digest_of(report()).html == "<b>Demo</b> · Dec 22\nNothing new today."
    failed = SourceFailure(source_id="feed", error="timeout", retryable=True)
    gap = CoverageInfo(sources_checked=["feed"], sources_failed=[failed])
    text = digest_of(report(1, outcome="partial", coverage=gap)).html
    assert text.endswith("\n\n⚠ feed unreachable: partial results, retried next run")


def test_extras_are_not_findings():
    found = report(3).envelope
    for item, pick in zip(found.items, ("top", "community", "update"), strict=True):
        item.service_fields["pick"] = pick
    assert [item.id for item in found.findings] == ["demo:1"]


def manifest(**ui) -> Manifest:
    description = demo_ui().describe().model_copy(update=ui)
    return Manifest(
        service_id="demo",
        implementation_version="1",
        contract_version="1.0",
        capabilities={},
        supported_operations=["collect", "analyze"],
        config_schema={"type": "object"},
        operation_input_schemas={"collect": {}, "analyze": {}},
        ui=description.model_dump(),
    )


def test_a_manifest_names_what_a_plain_run_and_a_plain_message_start():
    assert manifest().primary_operation == "collect"
    assert manifest(primary_operation="analyze").primary_operation == "analyze"
    assert manifest(message=Message(operation="analyze", help="Send a link.")).ui.message
    with pytest.raises(ValueError, match="ui.message.operation"):
        manifest(message=Message(operation="other", help="Send a link."))
