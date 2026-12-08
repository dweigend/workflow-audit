# Workflow Audit

**Local diagnostics for AI coding-agent sessions.** Workflow Audit reads the
session logs your agents already write — Claude Code, Codex, Antigravity, and
T3 Code — and tells you where the tokens went and which patterns keep wasting
them.

It runs entirely on your machine, makes no model or network calls, and gives
the same answer every time for the same input.

> **Status:** early and evolving. Session ingest and the deterministic audit
> engine work today. A dashboard and skill analysis tools are planned.

## The Problem

Agents are very good at producing. Ask for five variants and you get five. Add
a review pass, a second model to check the first, a few subagents, and every
step looks reasonable on its own. Put together, they burn tokens faster than
they add value, and the codebase grows faster than anyone's understanding of
it.

Reading transcripts doesn't scale past a few dozen threads. Workflow Audit
measures instead, continuously and from outside the agent.

## What It Measures

| Signal | What you learn |
| --- | --- |
| **Startup overhead** | How many characters and tokens your instruction files, skills, and MCP tool schemas cost before you type a word, checked against a budget you set. |
| **Cache drops** | Turns where the prompt cache stopped hitting and fresh input tokens spiked. |
| **Context bloat** | Sudden context jumps and oversized tool outputs. |
| **Tool loops** | Repeated tool calls with the same arguments, and duplicate reads of the same data. |
| **Error stagnation** | The same error recurring within a thread, plus interrupts, rejected approvals, and reverts. |
| **Delegation patterns** | Subagent fan-out, oversized child or orchestrator contexts, review rounds, and parallel worktrees. |

Findings are ranked per thread, so the worst offenders surface first. In
practice the best fix is often a deletion: an MCP server that costs more
context than it saves, a skill that loads but is never followed, a review step
that rarely changes the outcome.

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/dweigend/workflow-audit.git
cd workflow-audit
uv sync --all-packages
```

Create a local config from the example. It lives outside the repository and
never needs to be committed:

```sh
mkdir -p ~/.config/workflow-audit/agent-instructions
cp examples/overlay/config.toml ~/.config/workflow-audit/
cp examples/agent-instructions/AGENTS.example.md \
   ~/.config/workflow-audit/agent-instructions/AGENTS.md
```

Edit `~/.config/workflow-audit/config.toml` to enable the agents you use and
point at your own instruction files. Then:

```sh
# Measure what loads into every session at startup
uv run workflow-audit startup

# Import sessions (read-only; first run scans everything)
uv run workflow-ingest run --backfill

# Audit the last seven days
uv run workflow-audit run --window 7d

# Export one thread as a Mermaid diagram
uv run workflow-audit thread <thread-id> --mermaid
```

Add `--format json` to `run` or `startup` for machine-readable output. Later
`workflow-ingest run` calls pick up where the last one stopped.

Query a completed audit with `summary`, `outliers`, or `findings`. Preview the
evidence for an optional model diagnosis with
`uv run workflow-audit diagnose --top 2 --dry-run --format json`. See the
[audit engine guide](services/audit-engine/README.md#query-and-diagnose) for
runner setup and examples.

## How It Works

1. **Ingest** reads agent logs out of band. It never patches a harness or
   writes to its files, and it keeps working when logs are compacted.
2. **Audit** runs deterministic detectors over the imported sessions and stores
   findings, per-thread scores, and execution graphs.
3. **You decide.** Nothing rewrites your skills or instructions. Findings point
   at evidence; changes stay a human call.

Your data stays in a local SQLite store outside the repository. Your
configuration — source paths, budgets, thresholds — stays in a private config
directory. This repository holds only the generic engine and anonymized
examples.

## Learn More

| | |
| --- | --- |
| [docs/MOTIVATION.md](docs/MOTIVATION.md) | Why this project exists, from a practitioner's point of view. |
| [docs/RESEARCH.md](docs/RESEARCH.md) | The research behind the design, with references. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, contracts, and data boundaries. |
| [examples/](examples/) | A sample config and a sample agent instruction file. |
| [services/audit-engine](services/audit-engine/README.md) | Detector inputs, thresholds, and the startup budget in detail. |
| [services/ingest](services/ingest/README.md) | Supported sources and ingest options. |

Contributors: see [docs/CODING_STANDARDS.md](docs/CODING_STANDARDS.md) and
[docs/NAMING_CONVENTIONS.md](docs/NAMING_CONVENTIONS.md).

## License

[MIT](LICENSE)
