# Workflow Audit

Continuous, read-only diagnostics for coding-agent workflows: see where tokens
go, what your agents actually did against what you planned, and which skills
earn their place.

> **Status:** work in progress. The `M0` contracts are being built first;
> `M1`–`M5` follow in stages. Commands shown below describe the intended
> interface and will run once their modules land.

## Why I Built This

Models are very good at producing. Ask for five variants and you get five.
Add a review pass, a council of reviewers, a second model to check the first,
and each step looks reasonable on its own. Put together, they become a
production cascade: token usage climbs, the codebase grows faster than my
understanding of it, and the run ends with more output than anyone can read.
I wanted a practical balance: spec-driven building that stays efficient, room
for creative experimentation, and neither of them paid for with code bloat or
runaway token bills.

I come from data science and statistics, where you don't claim to understand a
system until you've measured it continuously. Agentic workflows across several
harnesses and models are too complex to oversee by reading transcripts. So
Workflow Audit treats diagnostics as a fixed function of the harness, not a
one-off investigation. The point is not to optimize the harness in the
abstract. It is to find recurring failures, apply the smallest intervention
that fixes them, and often to remove something instead of adding it. It also
serves a second goal I care about just as much: being able to follow which
architectural and feature decisions an agent made against my original intent,
so I can think along and learn instead of rubber-stamping a diff.

The longer version is in [docs/MOTIVATION.md](docs/MOTIVATION.md). The research
behind the design is in [docs/RESEARCH.md](docs/RESEARCH.md).

## Public Core vs. Private Overlay

Everything personal stays out of this repository. Settings, policies, skills,
and traces live in layers you control.

| Layer | Where it lives | What it holds |
| --- | --- | --- |
| **1 · Public core** | This repository (MIT) | The generic engine (`M0`–`M5`), versioned `GraphIR` contracts, config-driven harness adapters, declarative policy and review-regime profiles, synthetic or anonymized fixtures. No personal skills, rules, or host paths. |
| **2 · Private overlay** | A private second repository or your user config directory | Adapter source locations, budgets, model routing, your review and multi-seat regimes, deployment configuration, your canonical skill catalog, and your global agent instructions. |
| **3 · Local runtime** | Your machine only, never in Git | The analytical store, incremental watermarks, compaction-safe snapshots, raw traces, and API credentials stored with `0600` permissions. |

Configuration resolves in one direction, and later layers win:

```text
core defaults  →  private overlay  →  CLI flags
```

The overlay is found through `WORKFLOW_AUDIT_OVERLAY_DIR`, falling back to
`${XDG_CONFIG_HOME:-~/.config}/workflow-audit/`. Runtime data defaults to
`~/.local/share/workflow-audit/`. A fresh checkout works with the public
fixtures alone, so you can evaluate the core before pointing it at anything
real.

## How It Works

Six modules, each with a narrow interface and its own state. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full contract.

| Module | Planned location | Role |
| --- | --- | --- |
| `M0` Contracts | `packages/contracts` | Versioned schemas, TypeScript and Python bindings, `GraphIR` v1, and the pure `graphIRToMermaid` serializer. |
| `M1` Ingest | `services/ingest` | Source cursors, incremental archives, artifact manifests, and the local analytical store. CLI: `workflow-ingest`. |
| `M2` Audit engine | `services/audit-engine` | Deterministic detectors, findings, execution graphs, and digests. CLI: `workflow-audit`. |
| `M3` Dashboard | `apps/dashboard` | SvelteKit shell with a thin local read API; hosts the analyzer and creator routes. |
| `M4` Skill analyzer | `services/skill-analyzer` | Attribution, planned-vs-actual conformance, reviewable diff candidates, and A/B evaluation of skills. |
| `M5` Skill manager and creator | `tools/skill-cli` | Skill registry, budget and validation checks, and a `GraphIR`-to-skill compiler. CLI: `skill-cli`. |

The design rests on a few invariants:

- **Zero-patch, read-only ingest.** Adapters read traces out of band. They
  never patch a harness or copy its full database, and they keep cursors that
  survive log compaction.
- **Code before LLM.** Deterministic Tier 0 checks run first and cost no
  tokens. Optional Tier 1 analysis sees only pruned outlier subgraphs. Tier 2
  diagnosis runs only when you ask for it.
- **One shared graph.** `GraphIR` represents single-thread execution and
  multi-agent orchestration alike, so audits, conformance checks, the creator,
  and Mermaid export all speak the same format.
- **Evidence over assumption.** Requested and executed models are recorded
  separately. A skill can be `mentioned`, `loaded`, or `followed`, and the
  analyzer never promotes one to the next without evidence.
- **Human in the loop.** Audit and analysis never rewrite skills or
  instructions. They produce evidence-linked patches that you review and
  approve.

Adapters are configured for T3 Code, Claude Code, Codex CLI, Antigravity, and
Git, with Hermes and custom sources as optional additions. T3 Code matters here
as an orchestration surface: one place where several harnesses run side by
side, which is exactly where drift between them becomes visible.

The intended workflow, once the modules exist:

```sh
workflow-ingest run --backfill
workflow-audit run --window 7d
workflow-audit thread example-thread --mermaid
workflow-audit tier1 --limit 20
skill-cli check
```

## Documentation Map

| Document | What it covers |
| --- | --- |
| [docs/MOTIVATION.md](docs/MOTIVATION.md) | Why this project exists, in practitioner terms. |
| [docs/RESEARCH.md](docs/RESEARCH.md) | The 2026 research the design draws on, with design notes and references. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Modules, contracts, read/write boundaries, and planned entry points. |
| [docs/CODING_STANDARDS.md](docs/CODING_STANDARDS.md) | How code in this repository is written and reviewed. |
| [docs/NAMING_CONVENTIONS.md](docs/NAMING_CONVENTIONS.md) | Names for modules, contracts, files, and identifiers. |
| [docs/DESIGN.md](docs/DESIGN.md) | Dashboard design principles. |

## License

Released under the [MIT License](LICENSE).
