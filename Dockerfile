FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /uvx /bin/

WORKDIR /sdk
COPY . /sdk
RUN uv sync --no-dev --frozen

RUN mkdir -p /data && chown 1000:1000 /data
ENV AGENTIC_RUN_DATABASE_URL=sqlite+aiosqlite:////data/agent_runs.db
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV HOME=/tmp
VOLUME ["/data"]
USER 1000:1000
EXPOSE 8080

CMD ["uv", "run", "--no-sync", "uvicorn", "agentic_sdk.demo.dummy_agent:app", "--host", "0.0.0.0", "--port", "8080"]
