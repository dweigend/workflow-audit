import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from importlib.resources import files
from pathlib import Path

from workflow_audit_contracts import (
    NormalizedSpan,
    SkillArtifactManifest,
    ThreadSummary,
)

from ._extract import Review, classify_file, review_chain_rows
from ._files import private_rel_path
from ._values import (
    TOKEN_COLUMNS,
    Record,
    array,
    digest,
    encode,
    now_ms,
    populated,
    read_object,
    strings,
)

_RESULT_COLUMNS = (
    "result_chars",
    "result_tokens_est",
    "result_hash",
    "result_repr",
    "exit_code",
)
_SPAN_WIRE_FIELDS = {
    "thread_id": "threadId",
    "kind": "kind",
    "started_at_ms": "startedAtMs",
    "parent_span_id": "parentSpanId",
    "turn_id": "turnId",
    "duration_ms": "durationMs",
    "requested_model": "requestedModel",
    "executed_model": "executedModel",
}
_SPAN_ALIASES = {
    "id": "span_id",
    "parent_id": "parent_span_id",
    "started_ms": "started_at_ms",
}
_CACHE_FLAG = "inputIncludesCache"


def _add_v1_columns(db: sqlite3.Connection, schema: str) -> None:
    for definition in schema.split("CREATE TABLE IF NOT EXISTS ")[1:]:
        table = definition.split(maxsplit=1)[0]
        additions = [
            line.partition("--")[0].strip().rstrip(",")
            for line in definition.splitlines()
            if line.endswith("-- v1 addition")
        ]
        if not additions:
            continue
        existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        for column in additions:
            if column.split()[0] not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")


def _insert(table: str, row: Record) -> str:
    fields = ", ".join(row)
    binds = ", ".join(f":{name}" for name in row)
    return f"INSERT INTO {table} ({fields}) VALUES ({binds})"


def upsert(
    table: str, key: str, row: Record, updates: dict[str, str], where: str = ""
) -> str:
    assignments = ", ".join(f"{name}={value}" for name, value in updates.items())
    return (
        f"{_insert(table, row)} ON CONFLICT({key}) DO UPDATE SET {assignments} {where}"
    )


def replace_columns(row: Record, *keys: str) -> dict[str, str]:
    return {name: f"excluded.{name}" for name in row if name not in keys}


def _wire(
    model: type[NormalizedSpan | SkillArtifactManifest | ThreadSummary], data: Record
) -> str:
    model.from_wire(data)
    return encode(data)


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
        ).fetchone()[0]
        if version != "1":
            raise ValueError(f"Unsupported ingest schema version: {version}")
        schema = (
            files("workflow_ingest").joinpath("schema.sql").read_text(encoding="utf-8")
        )
        # Serialize schema checks and changes across concurrent ingest runs.
        connection.executescript("BEGIN IMMEDIATE;\n" + schema)
        _add_v1_columns(connection, schema)
        connection.commit()
        return connection
    except BaseException:
        connection.close()
        raise


def recompute_review_chains(db: sqlite3.Connection) -> None:
    """Refresh derived review fields on a migrated v1 store, including legacy rows."""
    db.execute("SAVEPOINT review_chains")
    try:
        _recompute_review_chains(db)
    except BaseException:
        db.execute("ROLLBACK TO review_chains")
        raise
    finally:
        db.execute("RELEASE review_chains")


def _recompute_review_chains(db: sqlite3.Connection) -> None:
    reviews = [
        Review(*row)
        for row in db.execute(
            """WITH lane_closures AS (
                 SELECT l.thread_id,l.branch,c.repo_root_hash,
                        max(coalesce(l.merged_at_ms,0),coalesce(l.branch_deleted_at_ms,0)) AS at
                 FROM git_branch_lanes l LEFT JOIN (
                   SELECT DISTINCT repo_key,repo_root_hash FROM git_commits
                   WHERE repo_root_hash IS NOT NULL
                 ) c ON c.repo_key=l.repo_key
                 WHERE l.merged_at_ms IS NOT NULL OR l.branch_deleted_at_ms IS NOT NULL
               )
               SELECT r.thread_id,coalesce(r.parent_thread_id,t.parent_thread_id),
                      t.title,r.reviewer_model,coalesce(r.started_at_ms,t.started_at_ms),
                      r.completed_at_ms,r.verdict,r.blocker_count,
                      max(coalesce(p.ended_at_ms,0),coalesce((
                        SELECT max(at) FROM lane_closures l
                        WHERE l.thread_id IN (r.thread_id,p.thread_id)
                           OR (l.repo_root_hash=t.workspace_root_hash AND l.branch=t.branch)
                           OR (l.repo_root_hash=p.workspace_root_hash AND l.branch=p.branch)
                      ),0))
               FROM review_outcomes r
               LEFT JOIN threads t ON t.thread_id=r.thread_id
               LEFT JOIN threads p ON p.thread_id=coalesce(r.parent_thread_id,t.parent_thread_id)"""
        )
    ]
    if not reviews:
        return
    latest = db.execute(
        """SELECT max(at) FROM (
             SELECT max(updated_at_ms) AS at FROM threads
             UNION ALL SELECT max(updated_at_ms) FROM watermarks
             UNION ALL SELECT max(completed_at_ms) FROM review_outcomes
             UNION ALL SELECT max(committed_at_ms) FROM git_commits
           )"""
    ).fetchone()[0]
    db.executemany(
        """UPDATE review_outcomes SET
               (review_chain_id,round_index,round_source,reviewer_key,new_blockers_r2_plus,chain_outcome)
                 = (?2,?3,?4,?5,?6,?7)
           WHERE thread_id=?1
             AND (review_chain_id,round_index,round_source,reviewer_key,new_blockers_r2_plus,chain_outcome)
                   IS NOT (?2,?3,?4,?5,?6,?7)""",
        review_chain_rows(reviews, latest or 0),
    )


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
    verify_kind: str | None = None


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

    def _row(self, sql: str, *parameters: object) -> sqlite3.Row | None:
        return self.db.execute(sql, parameters).fetchone()

    def includes(self, occurred_ms: int) -> bool:
        return self.since is None or occurred_ms >= self.since

    def cursor(self) -> Record:
        row = self._row(
            "SELECT cursor_value FROM watermarks WHERE source_id=?", self.source_id
        )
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
        repo_key: str | None = None,
    ) -> None:
        self.db.execute(
            """INSERT INTO threads (
                 thread_id, source_id, harness, title, started_at_ms, updated_at_ms, ended_at_ms,
                 worktree_flag, summary_json, project_key, native_session_id, worktree_strategy,
                 worktree_trigger, workspace_root_hash, branch, project_name, repo_key
               ) VALUES (:thread_id, :source_id, :harness, :title, :started_ms, :updated_ms, :ended_ms,
                         COALESCE(:worktree, 0), '{}', :project_key, :native_session_id,
                         :worktree_strategy, :worktree_trigger, :workspace_root_hash, :branch, :project_name, :repo_key)
               ON CONFLICT(thread_id) DO UPDATE SET
                 title=COALESCE(excluded.title, threads.title),
                 harness=CASE WHEN :authoritative OR threads.harness='unknown'
                              THEN excluded.harness ELSE threads.harness END,
                 started_at_ms=min(threads.started_at_ms, excluded.started_at_ms),
                 updated_at_ms=max(threads.updated_at_ms, excluded.updated_at_ms),
                 ended_at_ms=CASE WHEN :authoritative THEN excluded.ended_at_ms
                     ELSE COALESCE(max(threads.ended_at_ms, excluded.ended_at_ms),
                                   threads.ended_at_ms, excluded.ended_at_ms) END,
                 worktree_flag=COALESCE(:worktree, threads.worktree_flag),
                 project_key=COALESCE(excluded.project_key, threads.project_key),
                 native_session_id=COALESCE(excluded.native_session_id, threads.native_session_id),
                 worktree_strategy=COALESCE(excluded.worktree_strategy, threads.worktree_strategy),
                 worktree_trigger=COALESCE(excluded.worktree_trigger, threads.worktree_trigger),
                 workspace_root_hash=COALESCE(excluded.workspace_root_hash, threads.workspace_root_hash),
                 repo_key=COALESCE(excluded.repo_key, threads.repo_key),
                 branch=CASE WHEN :authoritative THEN excluded.branch ELSE threads.branch END,
                 project_name=CASE WHEN :authoritative THEN excluded.project_name ELSE threads.project_name END
               WHERE threads.source_id=excluded.source_id""",
            {
                "thread_id": thread_id,
                "source_id": self.source_id,
                "harness": harness,
                "title": title,
                "started_ms": started_ms,
                "updated_ms": updated_ms,
                "ended_ms": ended_ms,
                "project_key": project_key,
                "worktree": worktree,
                "authoritative": authoritative,
                "native_session_id": native_session_id,
                "worktree_strategy": worktree_strategy,
                "worktree_trigger": worktree_trigger,
                "workspace_root_hash": workspace_root_hash,
                "branch": branch,
                "project_name": project_name,
                "repo_key": repo_key,
            },
        )
        if self.since is not None and thread_id not in self.touched:
            # Paths from pruned events also need to be removed during replay.
            self.db.execute(
                """DELETE FROM span_file_ops WHERE thread_id=:thread_id
                    AND (rel_path GLOB '/*' OR rel_path GLOB 'home/*' OR rel_path GLOB 'Users/*')
                    AND EXISTS (SELECT 1 FROM threads WHERE thread_id=:thread_id AND source_id=:source_id)""",
                {"thread_id": thread_id, "source_id": self.source_id},
            )
        self.touched.add(thread_id)

    def has_span(self, span_id: str) -> bool:
        return self._row("SELECT 1 FROM spans WHERE span_id=?", span_id) is not None

    def span(self, span: Span, *, keep_first: bool = False) -> None:
        row = {
            _SPAN_ALIASES.get(field.name, field.name): getattr(span, field.name)
            for field in fields(Span)
        }
        del row["tokens"]
        tokens = span.tokens or {}
        trace = {
            "id": span.id,
            "kind": "trace",
            "locator": row.pop("locator"),
            "detail": row.pop("trace_detail"),
        }
        wire = {alias: row[name] for name, alias in _SPAN_WIRE_FIELDS.items()}
        wire.update(
            id=span.id,
            schemaVersion=1,
            sourceId=self.source_id,
            evidence=[populated(trace)],
            tokenUsage=tokens or None,
        )
        del row["turn_id"]
        row.update(
            {
                column: tokens.get(key)
                for key, column in TOKEN_COLUMNS.items()
                if key != "reasoningTokens"
            }
        )
        row.update(
            source_id=self.source_id,
            span_json=_wire(NormalizedSpan, populated(wire)),
            input_includes_cache=tokens.get(_CACHE_FLAG),
        )
        if keep_first:
            self._keep_span(row)
        else:
            updates = replace_columns(row, "span_id")
            updates.update(
                {
                    name: f"COALESCE(excluded.{name}, spans.{name})"
                    for name in _RESULT_COLUMNS
                }
            )
            self.db.execute(upsert("spans", "span_id", row, updates), row)
        at = span.started_ms
        self.thread(span.thread_id, span.harness, at, at + (span.duration_ms or 0))

    def _keep_span(self, row: Record) -> None:
        columns = (
            "input_includes_cache",
            "error_hash",
            "verify_kind",
            *_RESULT_COLUMNS,
        )
        updates = {name: f"COALESCE(spans.{name}, excluded.{name})" for name in columns}
        missing = " OR ".join(
            f"(spans.{name} IS NULL AND excluded.{name} IS NOT NULL)"
            for name in columns
        )
        self.db.execute(
            upsert("spans", "span_id", row, updates, f"WHERE {missing}"), row
        )
        if row["parent_span_id"] is None:
            return
        previous = self._row(
            "SELECT span_json FROM spans WHERE span_id=? AND parent_span_id IS NULL",
            row["span_id"],
        )
        if previous is not None:
            wire = read_object(previous[0])
            wire["parentSpanId"] = row["parent_span_id"]
            self.db.execute(
                "UPDATE spans SET parent_span_id=?, span_json=? WHERE span_id=?",
                (row["parent_span_id"], _wire(NormalizedSpan, wire), row["span_id"]),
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
        row = self._row(
            "SELECT started_at_ms, span_json, thread_id FROM spans WHERE span_id=?",
            span_id,
        )
        if row is None or occurred_ms < row[0]:
            return
        wire = read_object(row[1])
        wire["durationMs"] = occurred_ms - row[0]
        raw = _wire(NormalizedSpan, wire)
        results = ", ".join(
            f"{name}=COALESCE(:{name}, {name})" for name in _RESULT_COLUMNS
        )
        self.db.execute(
            f"""UPDATE spans SET duration_ms=:duration, error_hash=:error_hash,
                span_json=:wire_json, {results} WHERE span_id=:span_id""",
            {
                "span_id": span_id,
                "duration": wire["durationMs"],
                "error_hash": error_hash,
                "wire_json": raw,
                "result_chars": result_chars,
                "result_tokens_est": result_tokens_est,
                "result_hash": result_hash,
                "result_repr": result_repr,
                "exit_code": exit_code,
            },
        )
        self.db.execute(
            "UPDATE threads SET updated_at_ms=max(updated_at_ms, ?) WHERE thread_id=?",
            (occurred_ms, row[2]),
        )

    def clear_file_ops(self, span_id: str, op: str | None = None) -> None:
        sql = "DELETE FROM span_file_ops WHERE span_id=?"
        if op is None:
            self.db.execute(sql, (span_id,))
        else:
            self.db.execute(sql + " AND op=?", (span_id, op))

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
        if removed:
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
        rel_path = private_rel_path(path, root)
        added, deleted, hunk = stats or (None, None, None)
        row: Record = {
            "op_id": digest([span_id, rel_path, op]),
            "span_id": span_id,
            "thread_id": thread_id,
            "rel_path": rel_path,
            "op": op,
            "file_class": classify_file(rel_path),
            "lines_added": added,
            "lines_deleted": deleted,
            "hunk_hash": hunk,
        }
        updates = replace_columns(row, "op_id")
        for name in ("lines_added", "lines_deleted", "hunk_hash"):
            updates[name] = f"COALESCE(excluded.{name}, span_file_ops.{name})"
        self.db.execute(upsert("span_file_ops", "op_id", row, updates), row)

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
        result = self._row(
            "SELECT * FROM thread_provenance WHERE thread_id=? AND source_id=?",
            thread_id,
            self.source_id,
        )
        prior = dict(result) if result else {}
        expected = self.instructions.get(harness, ())
        seen = prior.get("delivered_instructions_json")
        delivery_known = delivered is not None or seen is not None
        observed = sorted(
            set(strings(json.loads(seen) if seen else [])) | set(delivered or ())
        )
        skills = prior.get("skills_loaded_json")
        loaded_skills = sorted(
            set(strings(json.loads(skills) if skills else [])) | set(loaded)
        )
        catalog = available
        if catalog is None:
            catalog = (
                array(json.loads(prior.get("skills_available_json") or "null")) or None
            )
        row = {
            "thread_id": thread_id,
            "source_id": self.source_id,
            "system_prompt_hash": system or prior.get("system_prompt_hash"),
            "meta_prompt_hash": meta or prior.get("meta_prompt_hash"),
            "skills_available_json": encode(
                [item for item in catalog if isinstance(item, (str, dict))]
            )
            if catalog is not None
            else None,
            "skills_loaded_json": encode(loaded_skills) if loaded_skills else None,
            "expected_instructions_json": encode(expected),
            "delivered_instructions_json": encode(observed) if delivery_known else None,
            "delivery_gap_flag": delivery_known and bool(set(expected) - set(observed)),
        }
        updates = replace_columns(row, "thread_id", "source_id")
        where = "WHERE thread_provenance.source_id=excluded.source_id"
        self.db.execute(
            upsert("thread_provenance", "thread_id", row, updates, where), row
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
        raw = _wire(SkillArtifactManifest, wire)
        self.db.execute(
            "INSERT INTO artifact_manifests VALUES (?, ?, ?)",
            (wire["id"], wire["capturedAtMs"], raw),
        )

    def _latest_manifest(self, prefix: str) -> Record | None:
        row = self._row(
            """SELECT manifest_json FROM artifact_manifests WHERE manifest_id GLOB ?
                            ORDER BY captured_at_ms DESC, rowid DESC LIMIT 1""",
            prefix + "*",
        )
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
        self.db.executemany(
            "UPDATE threads SET summary_json=? WHERE thread_id=?",
            ((self._summary(thread_id), thread_id) for thread_id in self.touched),
        )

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
            self.db.executemany(
                """UPDATE thread_provenance SET expected_instructions_json=?, delivery_gap_flag=?
                   WHERE thread_id=? AND source_id=?""",
                self._instruction_updates(rows, moved),
            )

    def _instruction_updates(
        self, rows: list[sqlite3.Row], moved: set[str]
    ) -> Iterable[tuple[str, bool, str, str]]:
        for thread_id, expected_json, delivered_json in rows:
            expected = [
                item
                for item in array(json.loads(expected_json))
                if not isinstance(item, str) or item not in moved
            ]
            delivered = (
                array(json.loads(delivered_json)) if delivered_json is not None else []
            )
            gap = delivered_json is not None and any(
                item not in delivered for item in expected
            )
            yield encode(expected), gap, thread_id, self.source_id

    def _summary(self, thread_id: str) -> str:
        row = self._row(
            """SELECT t.harness, t.title, t.started_at_ms AS startedAtMs, t.ended_at_ms AS endedAtMs,
                      totals.*
               FROM threads t CROSS JOIN (
                   SELECT count(*) AS spanCount, sum(input_tokens) AS inputTokens,
                          sum(output_tokens) AS outputTokens, sum(cache_read_tokens) AS cacheReadTokens,
                          sum(cache_write_tokens) AS cacheWriteTokens,
                          sum(json_extract(span_json, '$.tokenUsage.reasoningTokens')) AS reasoningTokens
                   FROM spans WHERE thread_id=?
               ) AS totals WHERE t.thread_id=? AND t.source_id=?""",
            thread_id,
            thread_id,
            self.source_id,
        )
        if row is None:
            raise ValueError(f"Thread ID collision: {thread_id}")
        wire = dict(row)
        tokens = populated({name: wire.pop(name) for name in TOKEN_COLUMNS})
        wire.update(
            schemaVersion=1,
            sourceId=self.source_id,
            threadId=thread_id,
            tokenUsage=tokens or None,
        )
        return _wire(ThreadSummary, populated(wire))
