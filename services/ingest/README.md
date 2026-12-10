# Workflow Audit ingest

Ingest reads local logs and Git history into a v2 SQLite store. It requires
Python 3.12 or later and uv. Use `zstd` for compressed Codex archives and Git
for the repository collector.

Copy the [example overlay](../../examples/overlay/config.toml) to your local
configuration directory, then configure the sources you want to import.
Available adapters are `claude_jsonl`, `codex_jsonl`, `antigravity_jsonl`,
`t3_sqlite`, and `git_repos`. Use a distinct source name for each input or
repository.

```sh
uv run workflow-ingest run --backfill
uv run workflow-ingest run --source claude
```

A plain run resumes from the last committed cursor for each source.
`--backfill` rescans with stable record IDs. `--since ISO` imports observations
at or after that time and leaves ordinary cursors untouched. Repeat
`--source NAME` to select multiple enabled sources. A failed source rolls
back its store writes. Previously committed sources keep their output.

Use `--transcript-sidecar` to store local transcript text and diffs in
`transcripts.local.sqlite`, a separate FTS5 database with mode `0600`.
The engine can use it for the thread flythrough. The
[ingest schema](src/workflow_ingest/schema.sql) defines the core `ingest.sqlite`
store.

Both CLIs read `config.toml` from
`${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/` by default. Override the
directory with `WORKFLOW_AUDIT_OVERLAY_DIR` or `--overlay`. Relative config paths
resolve from the overlay. The data directory defaults to
`${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/`. Override it with overlay
`data_dir`, `WORKFLOW_AUDIT_DATA_DIR`, or `--data-dir`, in ascending order.
Keep it outside Git worktrees. To move from a v1 store, backfill into a fresh
directory and point both CLIs at it.
