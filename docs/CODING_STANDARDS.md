# Coding standards

Start with the smallest cohesive change that serves a public use case. Keep
domain rules independent of the dashboard, source formats, and storage engines.
See [architecture](ARCHITECTURE.md) for module ownership.

## Code and contracts

- Keep calculation, serialization, and policy evaluation pure where practical.
  Put reads, writes, network calls, and clock access at explicit boundaries.
- Validate external data on entry. Document public behavior, errors, and side
  effects. Define a runnable consumer example when adding a public entry point.
- Keep functions and files focused. Around 20 lines per function or 200 lines
  per file can signal that a review should look for mixed responsibilities.
- Make incremental operations safe to retry. Advance watermarks only after
  the corresponding output is durable.

| Area | TypeScript | Python |
| --- | --- | --- |
| Runtime | Bun with a committed `bun.lock` | Python 3.12 or later and `uv` with a committed `uv.lock` |
| Types | Strict mode, `unknown` for external inputs until validated, discriminated unions for variants | Complete type annotations, Pydantic v2 at system boundaries, explicit types in place of `Any` |
| Layout | Package entry points with internal modules kept private | Source packages under `src/`, test files named `test_*.py` |
| Checks once configured | `bun run check` for types, tests, contracts, build, and consumer examples | `uv run ruff format --check`, `uv run ruff check`, `uv run ty check` |

## Keep the codebase small

1. Give each tab one engine projection. Reuse it for the tab CLI and dashboard.
2. Derive signals once in ingest. Read those fields in the engine, including
   canonical thread IDs, verification flags, and review outcomes.
3. Parse each source record once. Extract the fields needed by all consumers
   during that pass.
4. Implement a feature when a current use case needs it. Keep speculative
   hooks, flags, and extension points out of the code.
5. Keep one anonymized [dashboard fixture](../apps/dashboard/fixtures/dashboard.json)
   with populated, empty, and flythrough views.
6. Compute statistics in Python. Let the dashboard format and display the
   results.
7. Run [`scripts/loc-budget.sh`](../scripts/loc-budget.sh) to enforce the line
   caps. Ingest has 4,050 lines, the engine 2,400, the dashboard 2,800, and
   root scripts 120, with 9,000 lines total. The count excludes Markdown,
   lockfiles, JSON fixtures, and shared server-ui assets and code.

## Verification

Run the existing checks affected by the change. Add focused behavioral tests
for a specific regression the existing suite would miss. Prefer observable
results through public entry points and use small, anonymized fixtures.

Run `bash scripts/check-oss-hygiene.sh` before committing. It checks both the
Git index and tracked working-tree contents for home paths, Tailnet domains,
and common credential formats, and rejects personal agent instruction files
(`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`). It reports matching file paths. Review staged
fixtures, documentation, and configuration for identifying data and secrets
before publication.
