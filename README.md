# Workflow Audit

Workflow Audit measures how local coding-agent sessions use context, where
reviews stall, and how parallel work touches the same files. It reads logs
from Claude Code, Codex, Antigravity, and T3 Code, along with Git history.

Ingest and analysis run locally without model or network calls. The v3 CLI
emits the data for six views. The server-ui dashboard is in development.

## What It Measures

| View | What you learn |
| --- | --- |
| Reviews | Which round ended each review chain, how many chains stayed open, and how often later rounds raised new blockers. |
| Context | Verification failures, repeated errors, and exact retries by context size, with a breakdown for a selected thread. |
| Worktrees | Stale worktrees, threads with zero writes, and overlapping writes across threads, including shared files. |
| Files | Where edits and line growth concentrate, which files grow during repeated edits, and which files change together. |
| Compare | How measured friction varies with context, review rounds, worktree use, delegation depth, file count, and tokens. It also compares model and review pairings. |
| Graph | Which threads delegated work and how their descendants are connected. |

`workflow-audit startup` measures a separate cost. It counts configured
instructions and skill frontmatter, estimates tokens from local MCP tool
schemas, and checks the configured character budget.

## Quickstart

Requires Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/dweigend/workflow-audit.git
cd workflow-audit
uv sync --all-packages
mkdir -p ~/.config/workflow-audit/agent-instructions
cp examples/overlay/config.toml ~/.config/workflow-audit/
cp examples/agent-instructions/AGENTS.example.md \
  ~/.config/workflow-audit/agent-instructions/AGENTS.md
```

In `~/.config/workflow-audit/config.toml`, enable the sources you use and check
that their paths point to your logs. The `[startup.claude-code]` table lists
the files to measure at startup. Then run:

```sh
uv run workflow-ingest run --backfill
uv run workflow-audit dashboard-view --tab all --window 30d
uv run workflow-audit startup
```

Later ingest runs resume where they stopped. To switch from a v1 store,
backfill into a fresh data directory. The store and configuration stay
outside the repository.

## Learn More

- [Ingest](services/ingest/README.md) covers sources, paths, and the optional transcript sidecar.
- [Audit engine](services/audit-engine/README.md) covers filters, the thread flythrough, and startup configuration.
- [Architecture](docs/ARCHITECTURE.md) follows the data from source logs to the dashboard.
- [Motivation](docs/MOTIVATION.md) explains why the project exists.
- [Coding standards](docs/CODING_STANDARDS.md) and [naming conventions](docs/NAMING_CONVENTIONS.md) cover contributions.

## License

[MIT](LICENSE)
