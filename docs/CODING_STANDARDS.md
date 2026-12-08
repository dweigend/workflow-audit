# Coding standards

Start with the smallest cohesive change that serves a public use case. Keep
domain rules independent of the dashboard, source formats, and storage engines.
See [architecture](ARCHITECTURE.md) for module ownership.

## Code and contracts

- Keep calculation, serialization, and policy evaluation pure where practical.
  Put reads, writes, network calls, and clock access at explicit boundaries.
- Validate external data on entry. Document public behavior, errors, and side
  effects. Define a runnable consumer example when adding a public entry point.
- Use the contract schemas in `packages/contracts` as the source for shared
  contracts. Version incompatible changes and validate the same anonymized
  examples in both languages.
- Keep functions and files focused. Around 20 lines per function or 200 lines
  per file can signal that a review should look for mixed responsibilities.
- Make incremental operations safe to retry. Advance watermarks only after
  the corresponding output is durable.

| Area | TypeScript | Python |
| --- | --- | --- |
| Runtime | Bun with a committed `bun.lock` | Python 3.12 or later and `uv` with a committed `uv.lock` |
| Types | Strict mode, `unknown` for external inputs until validated, discriminated unions for variants | Complete type annotations, Pydantic v2 at system boundaries, explicit types in place of `Any` |
| Layout | Package entry points with internal modules kept private | Source packages under `src/`, test files named `test_*.py` |
| Checks once configured | `bun run check` for types, tests, contracts, build, and consumer examples | `uv run ruff format --check`, `uv run ruff check`, `uv run ty check`, and `uv run pytest` |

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
