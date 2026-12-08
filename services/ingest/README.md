# Workflow Audit ingest

Run with Python 3.12 or later and uv. Codex archives ending in `.zst` require
`zstd` on PATH. The Git collectors require Git.

```sh
uv run --project services/ingest workflow-ingest run --overlay /path/to/overlay --backfill
```

By default, the service looks for `config.toml` in
`${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/`. Override the overlay with
`WORKFLOW_AUDIT_OVERLAY_DIR` or `--overlay`. Installations start with no configured
sources. Relative configuration paths are relative to the overlay directory.

```toml
[sources.orchestrator]
adapter = "t3_sqlite"
path = "inputs/statev2.sqlite"

[sources.claude]
adapter = "claude_jsonl"
path = "inputs/claude-projects"

[sources.codex]
adapter = "codex_jsonl"
path = "inputs/codex" # Contains sessions/ and archived_sessions/.

[sources.antigravity]
adapter = "antigravity_jsonl"
path = "inputs/antigravity"

[sources.repository]
adapter = "git_repos"
path = "inputs/repository"
mainline = "refs/heads/main" # Optional; defaults to origin/HEAD, main, or master when present.

[sources.guard]
adapter = "guard_log"
path = "inputs/guard.log"

[sources.startup]
adapter = "artifact_manifest"

[sources.startup.artifacts.instructions]
kind = "instructions" # Also accepts skill and mcp_config.
path = "artifacts/AGENTS.md"
```

Use a distinct source name for each input or repository. Set `enabled = false` to
skip a configured source. Repeat `--source NAME` to run a subset. The output
directory defaults to `${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/`.
An overlay `data_dir`, `WORKFLOW_AUDIT_DATA_DIR`, and `--data-dir` override that
default in ascending order. The directory must be outside Git worktrees.

An ordinary run resumes each source's last committed cursor. `--backfill`
rescans from the beginning with stable record IDs. `--since ISO` imports
observations at or after the given time (UTC when the timezone is omitted) and
leaves ordinary cursors untouched. Each source commits its observations and
cursor together. A failing source exits with an error and rolls back its store
writes. Earlier sources in the same run retain their committed output.

T3 uses a read-only SQLite snapshot. JSONL collectors skip malformed records
and defer incomplete final lines in live logs. Antigravity keeps sanitized
snapshots under `archives/antigravity/`, allowing a backfill to restore
previously observed steps after source compaction. Git records commits
reachable from local and remote branch refs, plus the checked-out commit and
configured mainline. Artifact manifests record the SHA-256 of local bytes and,
when available, the latest Git commit affecting the file. The SQLite schema is
defined in [Store Schema](../../docs/STORE_SCHEMA.md).
