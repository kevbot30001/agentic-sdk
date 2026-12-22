"""HTTP endpoints for an agent's own pages. Private network only, like every agent route."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import Response

from ..contracts.common import ErrorCode
from ..contracts.ui import UiDigest, UiMarkdown, UiPage, UiRequest, UiWidget, UiWidgetRequest
from ..ui import ServiceUI
from .errors import AgentError


def add_ui_routes(app: FastAPI, ui: ServiceUI) -> None:
    @app.post("/v1/ui/view/{view}", response_model=UiPage, tags=["ui"])
    async def ui_view(view: str, payload: UiRequest) -> UiPage:
        if not ui.has_view(view):
            raise AgentError(404, ErrorCode.NOT_FOUND, f"this service has no view {view!r}")
        return await ui.render_view(view, payload)

    @app.post("/v1/ui/widget", response_model=UiWidget, tags=["ui"])
    async def ui_widget(payload: UiWidgetRequest) -> UiWidget:
        if not ui.has_widget:
            raise AgentError(404, ErrorCode.NOT_FOUND, "this service has no widget")
        return await ui.render_widget(payload)

    @app.post("/v1/ui/markdown", response_model=UiMarkdown, tags=["ui"])
    async def ui_markdown(payload: UiRequest) -> UiMarkdown:
        if not ui.has_markdown or payload.report is None:
            raise AgentError(404, ErrorCode.NOT_FOUND, "no Markdown export for this report")
        return await ui.render_markdown(payload)

    @app.post("/v1/ui/digest", response_model=UiDigest, tags=["ui"])
    async def ui_digest(payload: UiRequest) -> UiDigest:
        if not ui.has_digest or payload.report is None:
            raise AgentError(404, ErrorCode.NOT_FOUND, "no digest for this report")
        return await ui.render_digest(payload)

    @app.get("/v1/ui/stylesheet", tags=["ui"])
    async def ui_stylesheet() -> Response:
        if ui.css is None:
            raise AgentError(404, ErrorCode.NOT_FOUND, "this service has no stylesheet")
        return Response(ui.css, media_type="text/css")
