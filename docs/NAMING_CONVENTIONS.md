# Naming conventions

Use English for code, commands, schemas, and documentation. Use the same
domain term across languages, adapters, and the dashboard.

| Surface | Convention | Examples |
| --- | --- | --- |
| TypeScript values and functions | camelCase | `executedModel`, `graphIRToMermaid` |
| TypeScript types and Svelte components | PascalCase | `NormalizedSpan`, `ThreadExplorer.svelte` |
| TypeScript module and directory names | kebab-case | `audit-engine` |
| Python modules, functions, and variables | snake_case | `normalize_span`, `executed_model` |
| Python classes | PascalCase | `NormalizedSpan` |
| JSON fields | camelCase from the shared schema | `requestedModel`, `expectedHeadSha` |
| Schema discriminants | Stable lower snake_case | `skill_load`, `review_interview` |
| CLI commands and flags | kebab-case | `workflow-ingest`, `--dry-run` |

Use explicit units in measurements. Choose `durationMs` or `duration_ms` for
milliseconds and `contextDeltaTokens` or `context_delta_tokens` for token
changes. A ratio uses a 0–1 scale. A percentage uses a 0–100 scale.

A **source** is a configured telemetry input. A **harness** runs an agent. An
**adapter** reads one source format. A **span** records an observed operation.
A **finding** is an analysis result backed by evidence. A **review regime** is a
versioned set of rules for interpreting review evidence. A **projection** is a
generated harness-specific view of an artifact from the canonical catalog.

Use `mentioned`, `loaded`, and `followed` for the three skill evidence stages.
Keep `requestedModel` and `executedModel` distinct. Map Python names to the
canonical JSON fields at the serialization boundary. Update callers, tests,
and documentation together when renaming a contract.
