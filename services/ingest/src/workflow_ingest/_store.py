import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import TypedDict, Unpack

from ._extract import ResultFields, Review, classify_file, review_chain_rows
from ._files import private_rel_path
from ._sidecar import Kind, Message, Role
from ._values import TOKEN_COLUMNS, Record, count, digest, encode, now_ms, read_object

_SPAN_TOKEN_COLUMNS = {
    key: column for key, column in TOKEN_COLUMNS.items() if key != "reasoningTokens"
}
_RESULT_COLUMNS = ("result_chars", "result_tokens_est", "result_hash", "exit_code")


def upsert(table: str, key: str, row: Record, updates: dict[str, str]) -> str:
    fields = ", ".join(row)
    binds = ", ".join(f":{name}" for name in row)
    assignments = ", ".join(f"{name}={value}" for name, value in updates.items())
    return f"INSERT INTO {table} ({fields}) VALUES ({binds}) ON CONFLICT({key}) DO UPDATE SET {assignments}"


def replace_columns(row: Record, *keys: str) -> dict[str, str]:
    return {name: f"excluded.{name}" for name in row if name not in keys}


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=60, isolation_level=None)
    try:
        version = None
        tables = {
            row[0] for row in connection.execute("SELECT name FROM sqlite_schema")
        }
        if "schema_meta" in tables:
            row = connection.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
            version = row[0] if row else None
        if tables and version != "2":
            raise ValueError(
                f"Unsupported ingest schema version {version!r}; backfill into a new data directory"
            )
        connection.row_factory = sqlite3.Row
        if connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise OSError("Could not enable WAL for ingest.sqlite")
        connection.execute("PRAGMA synchronous=FULL")
        schema = (
            files("workflow_ingest").joinpath("schema.sql").read_text(encoding="utf-8")
        )
        connection.executescript("BEGIN IMMEDIATE;\n" + schema)
        connection.commit()
        return connection
    except BaseException:
        connection.close()
        raise


def recompute_review_chains(db: sqlite3.Connection) -> None:
    reviews = [
        Review(*row)
        for row in db.execute(
            """SELECT r.thread_id,coalesce(r.parent_thread_id,t.parent_thread_id),
                      t.title,r.reviewer_model,coalesce(r.started_at_ms,t.started_at_ms),
                      r.completed_at_ms,r.verdict,r.blocker_count,coalesce(p.ended_at_ms,0)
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


@dataclass
class Span:
    span_id: str
    thread_id: str
    harness: str
    kind: str
    started_at_ms: int
    parent_span_id: str | None = None
    duration_ms: int | None = None
    requested_model: str | None = None
    executed_model: str | None = None
    tokens: Record | None = None
    context_total_tokens: int | None = None
    is_verify: bool = False
    tool_name: str | None = None
    tool_args_hash: str | None = None
    error_hash: str | None = None
    result_chars: int | None = None
    result_tokens_est: int | None = None
    result_hash: str | None = None
    exit_code: int | None = None


class ThreadDetails(TypedDict, total=False):
    title: str | None
    ended_ms: int | None
    project_key: str | None
    worktree: bool | None
    authoritative: bool
    native_session_id: str | None
    worktree_strategy: str | None
    worktree_trigger: str | None
    workspace_root_hash: str | None
    branch: str | None
    project_name: str | None
    repo_key: str | None


class Store:
    def __init__(
        self,
        connection: sqlite3.Connection,
        source_id: str,
        since: int | None,
        text_sink: Callable[[Message], None] | None = None,
    ):
        self.db, self.source_id, self.since = connection, source_id, since
        self.seen: set[str] = set()
        self.text_sink = text_sink

    def text(
        self,
        thread_id: str,
        span_id: str | None,
        at_ms: int,
        role: Role,
        kind: Kind,
        text: str | None,
        *,
        record_key: object = None,
    ) -> None:
        if self.text_sink is None or not text:
            return
        key = record_key if record_key is not None else (thread_id, span_id, kind)
        message_id = digest([self.source_id, key])
        body = text[:20_000].encode("utf-8", errors="replace").decode("utf-8")
        self.text_sink(Message(message_id, thread_id, span_id, at_ms, role, kind, body))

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
        **details: Unpack[ThreadDetails],
    ) -> None:
        row = dict.fromkeys(ThreadDetails.__annotations__) | details
        row.update(
            thread_id=thread_id,
            source_id=self.source_id,
            harness=harness,
            started_ms=started_ms,
            updated_ms=updated_ms,
        )
        result = self.db.execute(
            """INSERT INTO threads (
                 thread_id, canonical_thread_id, source_id, harness, title, started_at_ms, updated_at_ms, ended_at_ms,
                 worktree_flag, project_key, native_session_id, worktree_strategy,
                 worktree_trigger, workspace_root_hash, branch, project_name, repo_key
               ) VALUES (:thread_id, :thread_id, :source_id, :harness, :title, :started_ms, :updated_ms, :ended_ms,
                         COALESCE(:worktree, 0), :project_key, :native_session_id,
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
            row,
        )
        if not result.rowcount:
            raise ValueError(f"Thread ID collision: {thread_id}")

    def has_span(self, span_id: str) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM spans WHERE span_id=?", (span_id,)
        ).fetchone()
        return row is not None

    def span(self, span: Span, *, keep_first: bool = False) -> None:
        row = vars(span).copy()
        tokens = row.pop("tokens") or {}
        row.update(
            {column: tokens.get(key) for key, column in _SPAN_TOKEN_COLUMNS.items()}
        )
        cache_flag = tokens.get("inputIncludesCache")
        context = span.context_total_tokens or 0
        direct = None
        if span.kind == "llm" and context > 0:
            direct = 1
        elif span.kind == "llm" and span.harness == "claude_code" and cache_flag == 0:
            # Only native Claude separates fresh tokens from the cache.
            context = sum(
                count(row[key]) or 0
                for key in ("input_tokens", "cache_read_tokens", "cache_write_tokens")
            )
            direct = 0
        row.update(
            source_id=self.source_id,
            input_includes_cache=cache_flag,
            context_tokens=context if direct is not None else None,
            context_direct=direct,
        )
        if keep_first:
            updates = {
                name: f"COALESCE(spans.{name}, excluded.{name})"
                for name in ("parent_span_id", "error_hash", *_RESULT_COLUMNS)
            }
            updates["is_verify"] = "max(spans.is_verify, excluded.is_verify)"
        else:
            updates = replace_columns(row, "span_id")
            for name in _RESULT_COLUMNS:
                updates[name] = f"COALESCE(excluded.{name}, spans.{name})"
        self.db.execute(upsert("spans", "span_id", row, updates), row)
        at = span.started_at_ms
        self.thread(span.thread_id, span.harness, at, at + (span.duration_ms or 0))

    def finish_tool(
        self,
        span_id: str,
        at: int,
        error_hash: str | None,
        *,
        exit_code: int | None,
        **result: Unpack[ResultFields],
    ) -> None:
        row = dict.fromkeys(_RESULT_COLUMNS) | result
        row.update(span_id=span_id, at=at, error_hash=error_hash, exit_code=exit_code)
        results = ", ".join(
            f"{name}=COALESCE(:{name}, {name})" for name in _RESULT_COLUMNS
        )
        tool = self.db.execute(
            f"""UPDATE spans SET duration_ms=:at-started_at_ms, error_hash=:error_hash, {results}
                WHERE span_id=:span_id AND started_at_ms<=:at RETURNING thread_id""",
            row,
        ).fetchone()
        if tool:
            self.db.execute(
                "UPDATE threads SET updated_at_ms=max(updated_at_ms, ?) WHERE thread_id=?",
                (at, tool[0]),
            )

    def clear_file_ops(self, span_id: str, op: str | None = None) -> None:
        self.db.execute(
            "DELETE FROM span_file_ops WHERE span_id=? AND (? IS NULL OR op=?)",
            (span_id, op, op),
        )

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
        counts = stats or (None, None, None)
        identity = digest([span_id, rel_path, op])
        self.db.execute(
            """INSERT INTO span_file_ops VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(op_id) DO UPDATE SET
                 lines_added=coalesce(excluded.lines_added,lines_added),
                 lines_deleted=coalesce(excluded.lines_deleted,lines_deleted),
                 hunk_hash=coalesce(excluded.hunk_hash,hunk_hash)""",
            (
                identity,
                span_id,
                thread_id,
                rel_path,
                op,
                classify_file(rel_path),
                *counts,
            ),
        )

    def refresh_threads(self, t3_sources: set[str]) -> None:
        self.db.execute(
            """WITH inventory AS (
                 SELECT *, coalesce(native_session_id,CASE WHEN harness='antigravity'
                   AND thread_id GLOB 'antigravity:*' THEN substr(thread_id,13) END) AS native
                 FROM threads
               ), aliases AS (
                 SELECT thread_id, first_value(thread_id) OVER (
                   PARTITION BY harness, native, CASE WHEN nullif(native,'') IS NULL THEN thread_id END
                   ORDER BY (source_id IN (SELECT value FROM json_each(?))
                             OR thread_id GLOB 'thread:delegated-task:*'),
                            updated_at_ms DESC, thread_id
                 ) AS canonical_id
                 FROM inventory
               )
               UPDATE threads SET canonical_thread_id=aliases.canonical_id FROM aliases
               WHERE threads.thread_id=aliases.thread_id AND canonical_thread_id IS NOT aliases.canonical_id""",
            (encode(sorted(t3_sources)),),
        )
