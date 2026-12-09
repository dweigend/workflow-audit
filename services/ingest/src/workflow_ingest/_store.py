import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from workflow_audit_contracts import (
    NormalizedSpan,
    SkillArtifactManifest,
    ThreadSummary,
)

from ._extract import classify_file, normalize_rel_path
from ._values import (
    TOKEN_COLUMNS,
    Record,
    array,
    digest,
    encode,
    now_ms,
    populated,
    read_object,
)

_V1_ADDITIONS = {
    "spans": {
        "result_chars": "INTEGER",
        "result_tokens_est": "INTEGER",
        "result_hash": "TEXT",
        "result_repr": "TEXT",
        "exit_code": "INTEGER",
        "input_includes_cache": "INTEGER",
    },
    "threads": {
        "native_session_id": "TEXT",
        "worktree_strategy": "TEXT",
        "worktree_trigger": "TEXT",
        "workspace_root_hash": "TEXT",
        "branch": "TEXT",
        "project_name": "TEXT",
    },
    "git_commits": {
        "files_changed": "INTEGER",
        "insertions": "INTEGER",
        "deletions": "INTEGER",
        "prod_insertions": "INTEGER",
        "prod_deletions": "INTEGER",
        "test_insertions": "INTEGER",
        "test_deletions": "INTEGER",
        "repo_root_hash": "TEXT",
    },
}
_RESULT_COLUMNS = (
    "result_chars",
    "result_tokens_est",
    "result_hash",
    "result_repr",
    "exit_code",
)


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=60, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        if connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise OSError("Could not enable WAL for ingest.sqlite")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', '1')"
        )
        version = connection.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()
        if version[0] != "1":
            raise ValueError(f"Unsupported ingest schema version: {version[0]}")
        schema = (
            files("workflow_ingest").joinpath("schema.sql").read_text(encoding="utf-8")
        )
        # Serialize schema checks and changes across concurrent ingest runs.
        connection.executescript("BEGIN IMMEDIATE;\n" + schema)
        for table, additions in _V1_ADDITIONS.items():
            existing = {
                row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            for column, sql_type in additions.items():
                if column not in existing:
                    connection.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"
                    )
        connection.commit()
        return connection
    except BaseException:
        connection.close()
        raise


@dataclass(frozen=True)
class Span:
    id: str
    thread_id: str
    harness: str
    kind: str
    started_ms: int
    locator: str
    parent_id: str | None = None
    turn_id: str | None = None
    duration_ms: int | None = None
    requested_model: str | None = None
    executed_model: str | None = None
    tokens: Record | None = None
    context_total_tokens: int | None = None
    tool_name: str | None = None
    tool_args_hash: str | None = None
    error_hash: str | None = None
    result_chars: int | None = None
    result_tokens_est: int | None = None
    result_hash: str | None = None
    result_repr: str | None = None
    exit_code: int | None = None
    trace_detail: str | None = None


class Store:
    def __init__(
        self,
        connection: sqlite3.Connection,
        source_id: str,
        since: int | None,
        instructions: dict[str, tuple[str, ...]] | None = None,
        on_demand_instructions: dict[str, tuple[str, ...]] | None = None,
    ):
        self.db = connection
        self.source_id = source_id
        self.since = since
        self.instructions = instructions or {}
        self.on_demand_instructions = on_demand_instructions or {}
        self.touched: set[str] = set()
        self.seen: set[str] = set()

    def includes(self, occurred_ms: int) -> bool:
        return self.since is None or occurred_ms >= self.since

    def cursor(self) -> Record:
        row = self.db.execute(
            "SELECT cursor_value FROM watermarks WHERE source_id=?", (self.source_id,)
        ).fetchone()
        return read_object(row[0]) if row else {}

    def checkpoint(self, kind: str, previous: Record, current: Record) -> None:
        if self.since is None and current != previous:
            self.db.execute(
                """INSERT INTO watermarks VALUES (?, ?, ?, ?)
                   ON CONFLICT(source_id) DO UPDATE SET cursor_kind=excluded.cursor_kind,
                     cursor_value=excluded.cursor_value, updated_at_ms=excluded.updated_at_ms""",
                (self.source_id, kind, encode(current), now_ms()),
            )

    def thread(
        self,
        thread_id: str,
        harness: str,
        started_ms: int,
        updated_ms: int,
        *,
        title: str | None = None,
        ended_ms: int | None = None,
        project_key: str | None = None,
        worktree: bool | None = None,
        authoritative: bool = False,
        native_session_id: str | None = None,
        worktree_strategy: str | None = None,
        worktree_trigger: str | None = None,
        workspace_root_hash: str | None = None,
        branch: str | None = None,
        project_name: str | None = None,
    ) -> None:
        self.db.execute(
            """INSERT INTO threads (
                 thread_id, source_id, harness, title, started_at_ms, ended_at_ms,
                 updated_at_ms, project_key, worktree_flag, summary_json,
                 native_session_id, worktree_strategy, worktree_trigger, workspace_root_hash,
                 branch, project_name
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, 0), '{}', ?, ?, ?, ?, ?, ?)
               ON CONFLICT(thread_id) DO UPDATE SET
                 title=COALESCE(excluded.title, threads.title),
                 harness=CASE WHEN ? OR threads.harness='unknown' THEN excluded.harness
                              ELSE threads.harness END,
                 started_at_ms=min(threads.started_at_ms, excluded.started_at_ms),
                 ended_at_ms=CASE WHEN ? THEN excluded.ended_at_ms
                                  ELSE max(COALESCE(threads.ended_at_ms, excluded.ended_at_ms),
                                           COALESCE(excluded.ended_at_ms, threads.ended_at_ms)) END,
                 updated_at_ms=max(threads.updated_at_ms, excluded.updated_at_ms),
                 project_key=COALESCE(excluded.project_key, threads.project_key),
                 worktree_flag=COALESCE(?, threads.worktree_flag),
                 native_session_id=COALESCE(excluded.native_session_id, threads.native_session_id),
                 worktree_strategy=COALESCE(excluded.worktree_strategy, threads.worktree_strategy),
                 worktree_trigger=COALESCE(excluded.worktree_trigger, threads.worktree_trigger),
                 workspace_root_hash=COALESCE(excluded.workspace_root_hash, threads.workspace_root_hash),
                 branch=CASE WHEN ? THEN excluded.branch ELSE threads.branch END,
                 project_name=CASE WHEN ? THEN excluded.project_name ELSE threads.project_name END
               WHERE threads.source_id=excluded.source_id""",
            (
                thread_id,
                self.source_id,
                harness,
                title,
                started_ms,
                ended_ms,
                updated_ms,
                project_key,
                worktree,
                native_session_id,
                worktree_strategy,
                worktree_trigger,
                workspace_root_hash,
                branch,
                project_name,
                authoritative,
                authoritative,
                worktree,
                authoritative,
                authoritative,
            ),
        )
        if self.since is not None and thread_id not in self.touched:
            # Remove paths emitted by the old root normalization before replay
            # writes fresh file ops. Old paths may belong to pruned source events.
            self.db.execute(
                """DELETE FROM span_file_ops WHERE thread_id=?
                   AND (rel_path LIKE '/%' OR rel_path LIKE 'home/%' OR rel_path LIKE 'Users/%')
                   AND EXISTS (SELECT 1 FROM threads WHERE thread_id=? AND source_id=?)""",
                (thread_id, thread_id, self.source_id),
            )
        self.touched.add(thread_id)

    def has_span(self, span_id: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM spans WHERE span_id=?", (span_id,)
            ).fetchone()
            is not None
        )

    def span(self, span: Span, *, keep_first: bool = False) -> None:
        tokens = span.tokens or {}
        wire = populated(
            {
                "schemaVersion": 1,
                "id": span.id,
                "threadId": span.thread_id,
                "sourceId": self.source_id,
                "kind": span.kind,
                "startedAtMs": span.started_ms,
                "parentSpanId": span.parent_id,
                "turnId": span.turn_id,
                "durationMs": span.duration_ms,
                "requestedModel": span.requested_model,
                "executedModel": span.executed_model,
                "tokenUsage": tokens or None,
                "evidence": [
                    populated(
                        {
                            "id": span.id,
                            "kind": "trace",
                            "locator": span.locator,
                            "detail": span.trace_detail,
                        }
                    )
                ],
            }
        )
        NormalizedSpan.from_wire(wire)
        columns = (
            "span_id",
            "thread_id",
            "parent_span_id",
            "source_id",
            "harness",
            "kind",
            "started_at_ms",
            "duration_ms",
            "requested_model",
            "executed_model",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "context_total_tokens",
            "tool_name",
            "tool_args_hash",
            "error_hash",
            "span_json",
            "input_includes_cache",
            *_RESULT_COLUMNS,
        )
        values = (
            span.id,
            span.thread_id,
            span.parent_id,
            self.source_id,
            span.harness,
            span.kind,
            span.started_ms,
            span.duration_ms,
            span.requested_model,
            span.executed_model,
            *(tokens.get(key) for key in list(TOKEN_COLUMNS)[:4]),
            span.context_total_tokens,
            span.tool_name,
            span.tool_args_hash,
            span.error_hash,
            encode(wire),
            tokens.get("inputIncludesCache"),
            *(getattr(span, column) for column in _RESULT_COLUMNS),
        )
        if keep_first:
            additions = ("input_includes_cache", "error_hash", *_RESULT_COLUMNS)
            assignments = ", ".join(
                f"{column}=COALESCE(spans.{column}, excluded.{column})"
                for column in additions
            )
            missing = " OR ".join(
                f"(spans.{column} IS NULL AND excluded.{column} IS NOT NULL)"
                for column in additions
            )
            conflict = f"DO UPDATE SET {assignments} WHERE {missing}"
        else:
            conflict = "DO UPDATE SET " + ", ".join(
                f"{column}=COALESCE(excluded.{column}, spans.{column})"
                if column in _RESULT_COLUMNS
                else f"{column}=excluded.{column}"
                for column in columns[1:]
            )
        self.db.execute(
            f"INSERT INTO spans ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)}) "
            f"ON CONFLICT(span_id) {conflict}",
            values,
        )
        if keep_first and span.parent_id is not None:
            self._backfill_span_parent(span.id, span.parent_id)
        self.thread(
            span.thread_id,
            span.harness,
            span.started_ms,
            span.started_ms + (span.duration_ms or 0),
        )

    def _backfill_span_parent(self, span_id: str, parent_id: str) -> None:
        row = self.db.execute(
            "SELECT span_json FROM spans WHERE span_id=? AND parent_span_id IS NULL",
            (span_id,),
        ).fetchone()
        if row is not None:
            wire = read_object(row[0])
            wire["parentSpanId"] = parent_id
            NormalizedSpan.from_wire(wire)
            self.db.execute(
                "UPDATE spans SET parent_span_id=?, span_json=? WHERE span_id=?",
                (parent_id, encode(wire), span_id),
            )

    def finish_tool(
        self,
        span_id: str,
        occurred_ms: int,
        error_hash: str | None = None,
        *,
        result_chars: int | None = None,
        result_tokens_est: int | None = None,
        result_hash: str | None = None,
        result_repr: str | None = None,
        exit_code: int | None = None,
    ) -> None:
        row = self.db.execute(
            "SELECT started_at_ms, span_json, thread_id FROM spans WHERE span_id=?",
            (span_id,),
        ).fetchone()
        if row is None or occurred_ms < row[0]:
            return
        wire = read_object(row[1])
        wire["durationMs"] = occurred_ms - row[0]
        NormalizedSpan.from_wire(wire)
        self.db.execute(
            """UPDATE spans SET duration_ms=?, error_hash=?, span_json=?,
                 result_chars=COALESCE(?, result_chars),
                 result_tokens_est=COALESCE(?, result_tokens_est),
                 result_hash=COALESCE(?, result_hash),
                 result_repr=COALESCE(?, result_repr),
                 exit_code=COALESCE(?, exit_code)
               WHERE span_id=?""",
            (
                wire["durationMs"],
                error_hash,
                encode(wire),
                result_chars,
                result_tokens_est,
                result_hash,
                result_repr,
                exit_code,
                span_id,
            ),
        )
        self.db.execute(
            "UPDATE threads SET updated_at_ms=max(updated_at_ms, ?) WHERE thread_id=?",
            (occurred_ms, row[2]),
        )

    def record_file_op(
        self,
        op_id: str,
        span_id: str,
        thread_id: str,
        rel_path: str,
        op: str,
        file_class: str,
        *,
        lines_added: int | None = None,
        lines_deleted: int | None = None,
        hunk_hash: str | None = None,
    ) -> None:
        self.db.execute(
            """INSERT INTO span_file_ops (
                 op_id, span_id, thread_id, rel_path, op, file_class,
                 lines_added, lines_deleted, hunk_hash
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(op_id) DO UPDATE SET
                 span_id=excluded.span_id, thread_id=excluded.thread_id,
                 rel_path=excluded.rel_path, op=excluded.op, file_class=excluded.file_class,
                 lines_added=COALESCE(excluded.lines_added, span_file_ops.lines_added),
                 lines_deleted=COALESCE(excluded.lines_deleted, span_file_ops.lines_deleted),
                 hunk_hash=COALESCE(excluded.hunk_hash, span_file_ops.hunk_hash)""",
            (
                op_id,
                span_id,
                thread_id,
                rel_path,
                op,
                file_class,
                lines_added,
                lines_deleted,
                hunk_hash,
            ),
        )

    def clear_file_ops(self, span_id: str, op: str | None = None) -> None:
        if op is None:
            self.db.execute("DELETE FROM span_file_ops WHERE span_id=?", (span_id,))
        else:
            self.db.execute(
                "DELETE FROM span_file_ops WHERE span_id=? AND op=?", (span_id, op)
            )

    def remove_legacy_codex_item(
        self, span_id: str, thread_id: str, locator: str
    ) -> None:
        removed = self.db.execute(
            """DELETE FROM spans WHERE span_id=? AND thread_id=? AND source_id=?
                 AND harness='codex' AND kind='tool'
                 AND json_extract(span_json, '$.evidence[0].locator')=?
               RETURNING span_id""",
            (span_id, thread_id, self.source_id, locator),
        ).fetchone()
        if removed is not None:
            self.clear_file_ops(span_id)

    def file_op(
        self,
        span_id: str,
        thread_id: str,
        path: str,
        op: str,
        root: str | None = None,
        stats: tuple[int | None, int | None, str | None] | None = None,
    ) -> None:
        rel_path = normalize_rel_path(path, root)
        if rel_path.lower().startswith(("home/", "users/")):
            # Source-relative paths can already have an absolute prefix stripped.
            rel_path = normalize_rel_path("/" + rel_path)
        added, deleted, hunk = stats or (None, None, None)
        self.record_file_op(
            digest([span_id, rel_path, op]),
            span_id,
            thread_id,
            rel_path,
            op,
            classify_file(rel_path),
            lines_added=added,
            lines_deleted=deleted,
            hunk_hash=hunk,
        )

    def provenance(
        self,
        thread_id: str,
        harness: str,
        *,
        system: str | None = None,
        meta: str | None = None,
        available: Sequence[object] | None = None,
        loaded: Sequence[str] = (),
        delivered: Sequence[str] | None = None,
    ) -> None:
        row = self.db.execute(
            "SELECT * FROM thread_provenance WHERE thread_id=? AND source_id=?",
            (thread_id, self.source_id),
        ).fetchone()
        expected = self.instructions.get(harness, ())

        def previous(column: str) -> list[object]:
            return array(json.loads(row[column])) if row and row[column] else []

        observed = previous("delivered_instructions_json")
        delivery_known = delivered is not None or (
            row is not None and row["delivered_instructions_json"] is not None
        )
        observed = sorted(
            {item for item in [*observed, *(delivered or ())] if isinstance(item, str)}
        )
        loaded_skills = sorted(
            {
                item
                for item in [*previous("skills_loaded_json"), *loaded]
                if isinstance(item, str)
            }
        )
        catalog = (
            available if available is not None else previous("skills_available_json")
        )
        self.record_provenance(
            thread_id,
            system_prompt_hash=system or (row["system_prompt_hash"] if row else None),
            meta_prompt_hash=meta or (row["meta_prompt_hash"] if row else None),
            skills_available=[item for item in catalog if isinstance(item, (str, dict))]
            if available is not None or catalog
            else None,
            skills_loaded=loaded_skills or None,
            expected_instructions=expected,
            delivered_instructions=observed if delivery_known else None,
            delivery_gap_flag=delivery_known and bool(set(expected) - set(observed)),
        )

    def record_provenance(
        self,
        thread_id: str,
        *,
        system_prompt_hash: str | None = None,
        meta_prompt_hash: str | None = None,
        skills_available: Sequence[str | Record] | None = None,
        skills_loaded: Sequence[str | Record] | None = None,
        expected_instructions: Sequence[str | Record] | None = None,
        delivered_instructions: Sequence[str | Record] | None = None,
        delivery_gap_flag: bool = False,
    ) -> None:
        collections = (
            skills_available,
            skills_loaded,
            expected_instructions,
            delivered_instructions,
        )
        self.db.execute(
            """INSERT INTO thread_provenance (
                 thread_id, source_id, system_prompt_hash, meta_prompt_hash,
                 skills_available_json, skills_loaded_json, expected_instructions_json,
                 delivered_instructions_json, delivery_gap_flag
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(thread_id) DO UPDATE SET
                 system_prompt_hash=excluded.system_prompt_hash,
                 meta_prompt_hash=excluded.meta_prompt_hash,
                 skills_available_json=excluded.skills_available_json,
                 skills_loaded_json=excluded.skills_loaded_json,
                 expected_instructions_json=excluded.expected_instructions_json,
                 delivered_instructions_json=excluded.delivered_instructions_json,
                 delivery_gap_flag=excluded.delivery_gap_flag
               WHERE thread_provenance.source_id=excluded.source_id""",
            (
                thread_id,
                self.source_id,
                system_prompt_hash,
                meta_prompt_hash,
                *(
                    encode(list(entries)) if entries is not None else None
                    for entries in collections
                ),
                delivery_gap_flag,
            ),
        )

    def observe_manifest(self, entries: list[Record], state: str, at: int) -> None:
        prefix = digest(self.source_id) + ":"
        previous = self._latest_manifest(prefix)
        if previous is not None and digest(previous["artifacts"]) == state:
            return
        latest_at = self.db.execute(
            "SELECT max(captured_at_ms) FROM artifact_manifests"
        ).fetchone()[0]
        wire = {
            "schemaVersion": 1,
            "id": prefix + digest([previous["id"] if previous else None, state]),
            "capturedAtMs": max(at, latest_at + 1) if latest_at is not None else at,
            "artifacts": entries,
        }
        manifest = SkillArtifactManifest.from_wire(wire)
        self.db.execute(
            "INSERT INTO artifact_manifests VALUES (?, ?, ?)",
            (manifest.id, manifest.captured_at_ms, encode(wire)),
        )

    def _latest_manifest(self, prefix: str) -> Record | None:
        row = self.db.execute(
            """SELECT manifest_json FROM artifact_manifests WHERE manifest_id GLOB ?
               ORDER BY captured_at_ms DESC, rowid DESC LIMIT 1""",
            (prefix + "*",),
        ).fetchone()
        if row is not None:
            return read_object(row[0])

        # Older IDs contain only a state hash, so derive their source from the wire.
        for manifest_id, raw in self.db.execute(
            """SELECT manifest_id, manifest_json FROM artifact_manifests
               WHERE length(manifest_id)=64 ORDER BY captured_at_ms DESC, rowid DESC"""
        ):
            wire = read_object(raw)
            if manifest_id == digest(
                [self.source_id, {"digest": digest(wire["artifacts"])}]
            ):
                return wire
        return None

    def refresh_threads(self) -> None:
        for thread_id in self.touched:
            self._refresh_thread(thread_id)

    def refresh_on_demand_instructions(self) -> None:
        for harness, paths in self.on_demand_instructions.items():
            moved = set(paths) - set(self.instructions.get(harness, ()))
            if not moved:
                continue
            rows = self.db.execute(
                """SELECT p.thread_id,p.expected_instructions_json,p.delivered_instructions_json
                   FROM thread_provenance p JOIN threads t USING(thread_id)
                   WHERE p.source_id=? AND t.harness=?
                     AND EXISTS (SELECT 1 FROM json_each(p.expected_instructions_json) e
                                 JOIN json_each(?) m ON m.value=e.value)""",
                (self.source_id, harness, encode(sorted(moved))),
            ).fetchall()
            for thread_id, expected_json, delivered_json in rows:
                expected = [
                    entry
                    for entry in array(json.loads(expected_json))
                    if not isinstance(entry, str) or entry not in moved
                ]
                delivered = (
                    array(json.loads(delivered_json))
                    if delivered_json is not None
                    else []
                )
                self.db.execute(
                    """UPDATE thread_provenance SET expected_instructions_json=?,delivery_gap_flag=?
                       WHERE thread_id=? AND source_id=?""",
                    (
                        encode(expected),
                        delivered_json is not None
                        and any(entry not in delivered for entry in expected),
                        thread_id,
                        self.source_id,
                    ),
                )

    def _refresh_thread(self, thread_id: str) -> None:
        row = self.db.execute(
            "SELECT * FROM threads WHERE thread_id=? AND source_id=?",
            (thread_id, self.source_id),
        ).fetchone()
        if row is None:
            raise ValueError(f"Thread ID collision: {thread_id}")
        totals = self.db.execute(
            """SELECT COUNT(*), SUM(input_tokens), SUM(output_tokens), SUM(cache_read_tokens),
                      SUM(cache_write_tokens), SUM(json_extract(span_json, '$.tokenUsage.reasoningTokens'))
               FROM spans WHERE thread_id=?""",
            (thread_id,),
        ).fetchone()
        wire = populated(
            {
                "schemaVersion": 1,
                "sourceId": self.source_id,
                "threadId": thread_id,
                "harness": row["harness"],
                "title": row["title"],
                "startedAtMs": row["started_at_ms"],
                "endedAtMs": row["ended_at_ms"],
                "spanCount": totals[0],
                "tokenUsage": populated(
                    dict(zip(TOKEN_COLUMNS, tuple(totals)[1:], strict=True))
                )
                or None,
            }
        )
        ThreadSummary.from_wire(wire)
        self.db.execute(
            "UPDATE threads SET summary_json=? WHERE thread_id=?",
            (encode(wire), thread_id),
        )
