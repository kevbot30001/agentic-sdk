# Working on agentic-sdk

The contract between the platform and its agents, and what every agent would otherwise write
again: the wrapper that runs work, the model client, the page kit. How the parts fit together:
`agentic-platform/docs/architecture.md`.

- `contracts/` is the core. Both sides import it, so a change here is a change to every
  repository: add optional fields, don't rename or remove, and update `docs/agent-contract.md`.
- Nothing here knows an agent or the platform. If only one agent needs it, it belongs there.
- `wrapper/` may import `contracts/`; `ui/` may too; neither imports the other's inside except
  through `wrapper/ui_routes.py`.
- Test what fails silently: a run accepted twice, a stale attempt that still writes, a report
  that contradicts itself.
- After a change, run `make check` here and in the three other repositories.
