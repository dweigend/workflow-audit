# Architecture

Workflow Audit reads coding-agent traces, turns them into evidence you can inspect,
and uses that evidence to propose changes to skills and instructions. The modules
and entry points below are planned.

## Public core and private overlays

The public repository contains generic, config-driven harness adapters, pluggable
policy and review-regime profiles, and anonymized or synthetic fixtures. A fresh
checkout must be usable with public fixtures alone. Adapters get source locations
from configuration. Evaluators get thresholds, model choices, and review rules
from profiles.

User-local configuration lives under `${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/`.
An external private repository can supply an overlay. Keep raw transcripts,
deployment details, private policies, and the canonical catalog of private skills
in those private locations or in user-local data storage. Keep credentials in the
local environment or a secret store. Public fixtures must remove personal paths,
hostnames, repository names, native thread IDs, and credentials while preserving
the relationships needed by the test.

## Modules

Arrows point from a provider to a consumer. The dashed edges carry read-only
artifacts or dashboard routes across module boundaries.

```mermaid
flowchart TD
    M0["M0 · Contracts"]
    M1["M1 · Ingest"]
    M2["M2 · Audit engine"]
    M3["M3 · Dashboard"]
    M4["M4 · Skill analyzer"]
    M5["M5 · Skill manager and creator"]
    M0 --> M1 & M2 & M3 & M4 & M5
    M1 --> M2 & M4
    M2 --> M3 & M4
    M5 -. "manifest and expected GraphIR" .-> M4
    M4 -. "analyzer route" .-> M3
    M5 -. "creator route" .-> M3
```

| Module | Planned location | Responsibility and public surface |
| --- | --- | --- |
| M0 | `packages/contracts` | Owns the versioned schemas, TypeScript and Python bindings, and pure `graphIRToMermaid` serializer. |
| M1 | `services/ingest` | Owns source cursors, incremental archives, artifact manifests, and the local analytical store. Exposes `workflow-ingest` and read-only outputs. |
| M2 | `services/audit-engine` | Reads M1 output and owns detectors, findings, execution graphs, and digests. Exposes `workflow-audit`. |
| M3 | `apps/dashboard` | Owns the SvelteKit shell, a thin local read API, and presentation state. Displays audit outputs and hosts analyzer and creator routes. |
| M4 | `services/skill-analyzer` | Reads M1 and M2 output and M5 manifests and expected graphs. Owns attribution, conformance, reviewable diff candidates, and A/B evaluation results. Provides the `/skills/analyze` route. |
| M5 | `tools/skill-cli` | Owns the registry format, projections, budget and validation checks, and the GraphIR-to-skill compiler. Provides the standalone `skill-cli` and the `/skills/create` route. |

Every module has a narrow interface and can be exercised independently. Consumers
read public interfaces and artifacts. A module owns writes to its own state. The
dashboard assembles routes and delegates domain work to the owning module.

> **Time-boxed Stage 1.5 exception:** During the exploratory Stage 1.5 / Welle-1
> MVP, M2 remains the canonical owner of metric definitions while M3 temporarily
> computes read-only insight projections directly against `ingest.sqlite`
> (`apps/dashboard/src/lib/server/insights*.ts`) to keep interactive queries fast.
> Consolidating shared definitions (`review_chain_id`, model normalization, and
> insight views) back under M1/M2 is tracked for the next milestone (v3).

## Shared evidence contracts

`GraphIR` v1 is the shared graph format for audits, conformance, the creator, and
Mermaid export. It represents both single-thread execution and multi-agent
orchestration. Execution nodes include `user`, `llm`, `tool`, `skill_load`,
`verify_gate`, and `loop_cluster`. Orchestration nodes include `orchestrator`,
`delegate`, `council_seat`, `handoff`, `context_transfer`, and `review_interview`.

- `NormalizedSpan` records `requestedModel` and `executedModel` independently.
  A model mismatch requires evidence for both values. Missing evidence remains
  unknown.
- `SkillUsageSignal` distinguishes `mentioned` (named in a trace), `loaded`
  (artifact content observed in context), and `followed` (execution evidence
  supports following its instructions). A mention alone establishes a mention.
- `review_interview` captures a parent-thread decision on an architectural or
  requirements stop. Record the question, evidence, user decision, and follow-up
  task. Track technical stops such as a missing CI result or failed authentication
  separately.
- A review selects a profile and version for its recorded regime. Historical
  regimes such as `9/7` with R2 retain their own rules. A regime with `CLEAN`,
  `LOCAL FIXES`, and `STOP` can require the strictest seat verdict and bind
  candidate, base, diff, verification, and CI evidence to the reviewed revision,
  including `expectedHeadSha`. A changed base invalidates evidence under that regime.
  Preserve CI results, targeted counter-probes, and code inference as separate
  evidence types.

## Read and write boundaries

M1 reads source data out of band. The T3 SQLite adapter uses a read-only
connection with incremental watermarks. It never patches T3 or copies its full
database. Sources with rewriting logs need cursors and archives that survive
compaction. M1 can normalize configured T3, Claude Code, Codex, Antigravity, Git,
and guard-log sources, with Hermes as an optional adapter.

M2 runs deterministic Tier 0 checks first. These cover startup context and MCP
schema overhead, token and cache behavior, loops, friction, and orchestration.
Optional Tier 1 cloud analysis receives pruned outlier subgraphs. Tier 2 cloud
diagnosis runs on explicit request. Model routing and policy limits are configured.
Recurring, reliable model classifications can become deterministic rules.

M4 produces inspectable, evidence-linked patches for human review. Audit and
analysis never rewrite skills or instructions. M5 keeps the canonical catalog
separate from generated harness search paths. It previews changes before an
explicit user-approved projection or mount. Its checks cover startup budgets,
duplicate skills, broken links, hash drift, incompatible metadata, and unsafe
trust settings.

## Planned entry points

These examples describe the intended CLI. They will be runnable when their
modules land.

```sh
workflow-ingest run --backfill
workflow-audit run --window 7d
workflow-audit thread example-thread --mermaid
workflow-audit tier1 --limit 20
skill-cli check
```

Build contracts first, followed by ingest, deterministic audit, and the
dashboard. Add optional cloud analysis, then attribution and evaluation, then the
registry and visual creator. Add scheduling and deployment through local
configuration once the modules can run end to end.
