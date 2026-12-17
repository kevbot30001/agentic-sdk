# Dummy agent

The SDK ships a dummy agent for contract tests and for verifying platform-to-agent
plumbing without real sources or a model.

It is exposed as:

```bash
uv run uvicorn agentic_sdk.demo.dummy_agent:app --host 127.0.0.1 --port 8080
```

It returns a fixed, schema-valid report and supports the `echo_report` operation.
It does not contact any external source or model.
