# Report contract

Report schema version: **`1.0`**. The Pydantic model `ReportEnvelope` is the
source of truth; `report_json_schema()` exports JSON Schema. The wrapper validates
the report before exposing a run as succeeded.

## Envelope

| Field | Notes |
| --- | --- |
| `schema_version` | `1.0` |
| `run_id` | Must equal the wrapper logical run ID |
| `title` | Human-readable report title |
| `outcome` | `new_results`, `no_new_results`, or `partial` |
| `recap` | 1–600 characters; used for short Telegram recaps |
| `highlights` | Short list of key takeaways |
| `coverage` | Sources checked/failed, checkpoint summaries, items examined, an optional ordered `funnel` of `{label, count, detail}` selection stages, and notes |
| `sections` | Ordered sections with title, markdown text, optional item links, collapse flag |
| `items` | Structured items with stable IDs and evidence |
| `warnings` | Honest disclosure of partial coverage or limits |
| `source_references` | Source-level references and retrieval times |
| `generated_at` | Timezone-aware timestamp |
| `collection_window` | Optional `{start, end}` window used for this run |

## Outcome rules

- `new_results`: requires at least one item, no failed sources, and no warnings.
- `no_new_results`: requires zero items, no failed sources, and no warnings.
  Execution failures never produce this outcome; failures are run states, not
  report outcomes.
- `partial`: requires at least one failed source or warning. Partial reports may
  include items, sections, or nothing.

If any source fails or a warning is needed, the outcome must be `partial`.

## Coverage

- `sources_checked` includes every source attempted, including failed ones.
- `sources_failed` is a subset of `sources_checked`; each entry has `source_id`,
  `error`, and `retryable`.
- `items_examined` counts items looked at, not only reported items.
- `source_checkpoints` summarizes per-source progress (`source_id`, `checkpoint`,
  `advanced`). Source IDs must refer to checked sources.

Checkpoint advancement rules are agent-specific and must be documented by the
agent, but the baseline is:

- Advance a source checkpoint only after that source's items have been fully
  processed (including any required model analysis or durable deduplication).
- Do not advance the checkpoint for a failed source or for items that could not
  be processed; the next run must re-cover that gap.
- Collection progress derives from source checkpoints, not from the last
  scheduled instant.

## Items

| Field | Notes |
| --- | --- |
| `id` | Stable, service-namespaced ID such as `job-scout:greenhouse:123` |
| `type` | Lowercase type such as `job`, `paper`, or `example` |
| `title` | Item title |
| `source_url` | Original source URL |
| `dates` | Optional published/updated/deadline timestamps plus other relevant dates |
| `relevance` | Plain-language explanation of relevance |
| `priority_stars` | Optional 1–5 reading priority for the user's profile; not paper quality or model confidence |
| `evidence` | Supporting evidence snippets with kinds and optional URLs |
| `analysis_level` | `not_applicable`, `metadata_only`, `abstract_only`, or `full_text` |
| `service_fields` | Service-specific structured fields (JSON-compatible) |

Paper items must declare an `analysis_level` other than `not_applicable` so
abstract-only and full-text analysis are distinguishable.

`service_fields.pick` says why an item is in the report. The values `community`,
`suggestion`, `update` and `kit` mark extras: they are shown, but not counted as findings
(`EXTRA_PICKS`, `ReportEnvelope.findings`).

## Sections and rendering

- Item IDs must be unique within a report; section IDs must be unique and may
  reference only existing item IDs.
- Section `markdown` is rendered by the platform from trusted templates using
  sanitized Markdown, and report data is escaped. An agent's own pages
  ([ui.md](ui.md)) are cleaned by the platform before they are shown; agent scripts never
  run.
- Published reports are stable. Corrections create a new revision or replacement
  report linked with `supersedes_report_id`; history is not overwritten.
