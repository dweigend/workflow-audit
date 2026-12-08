import json
import sqlite3
from collections import defaultdict, deque
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from workflow_audit_contracts import NormalizedSpan, ThreadSummary, TokenUsage

from .telemetry import (
    Delegation,
    Guard,
    Revert,
    Snapshot,
    Span,
    Thread,
    TraceSpan,
    Transfer,
    span_metadata,
)


def _wire_v1(value: str) -> dict[str, Any]:
    data = json.loads(value)
    if not isinstance(data, dict) or "_fields_set" in data:
        raise ValueError("Ingest wire row must be a JSON object")
    version = data.get("schemaVersion")
    if isinstance(version, bool) or version != 1:
        raise ValueError("Unsupported ingest wire schema version")
    data["schemaVersion"] = 1
    return data


def _span(row: sqlite3.Row) -> Span:
    (
        span_id,
        thread_id,
        kind,
        started_ms,
        harness,
        input_tokens,
        output_tokens,
        cache_read,
        cache_write,
        context_tokens,
        tool_name,
        args_hash,
        error_hash,
        raw,
    ) = row
    data = _wire_v1(raw)
    if not span_id or data.get("id") != span_id or data.get("threadId") != thread_id:
        raise ValueError("Span wire IDs do not match the ingest row")
    entries = data.get("evidence")
    tokens = data.get("tokenUsage", {})
    wire: NormalizedSpan | TraceSpan
    usage = None
    metadata = {}
    if (
        isinstance(entries, list)
        and len(entries) == 1
        and isinstance(trace := entries[0], dict)
        and len(trace) == 3
        and trace.get("kind") == "trace"
        and isinstance(trace.get("id"), str)
        and trace["id"]
        and isinstance(trace.get("locator"), str)
        and trace["locator"]
        and "revision" not in data
        and data.get("kind") == kind
        and data.get("startedAtMs") == started_ms
        and isinstance(tokens, dict)
    ):
        # M1 validates the wire and mirrors the token fields in SQLite.
        # Plain trace locators need only their evidence ID for audit output.
        includes_cache = tokens.get("inputIncludesCache")
        if (
            includes_cache is None
            and harness == "claude_code"
            and trace["locator"].startswith("t3:provider_turn:")
        ):
            # Existing stores can have T3 turns from before the flag was added.
            includes_cache = True
        wire = TraceSpan(
            span_id,
            thread_id,
            kind,
            started_ms,
            trace["id"],
            data.get("parentSpanId"),
            data.get("turnId"),
            data.get("requestedModel"),
            data.get("executedModel"),
            input_includes_cache=includes_cache
            if isinstance(includes_cache, bool)
            else None,
        )
        if (
            (input_tokens is None and "inputTokens" in tokens)
            or (output_tokens is None and "outputTokens" in tokens)
            or (cache_read is None and "cacheReadTokens" in tokens)
            or (cache_write is None and "cacheWriteTokens" in tokens)
        ):
            usage = TokenUsage.model_validate(tokens)
    else:
        wire = NormalizedSpan.model_validate(data)
        metadata = span_metadata(wire)
        usage = wire.token_usage
    if usage is not None:
        if input_tokens is None:
            input_tokens = usage.input_tokens
        if output_tokens is None:
            output_tokens = usage.output_tokens
        if cache_read is None:
            cache_read = usage.cache_read_tokens
        if cache_write is None:
            cache_write = usage.cache_write_tokens

    return Span(
        wire=wire,
        harness=harness,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        context_tokens=context_tokens,
        tool_name=tool_name,
        tool_args_hash=args_hash,
        error_hash=error_hash,
        metadata=metadata,
    )


def _threads(connection: sqlite3.Connection, end_ms: int) -> dict[str, Thread]:
    result = {}
    for row in connection.execute(
        """SELECT thread_id, parent_thread_id, project_key, worktree_flag, updated_at_ms,
                  summary_json
           FROM threads WHERE started_at_ms <= ? ORDER BY started_at_ms, thread_id""",
        (end_ms,),
    ):
        data = _wire_v1(row["summary_json"])
        if not row["thread_id"] or data.get("threadId") != row["thread_id"]:
            raise ValueError("Thread summary ID does not match the ingest row")
        if "tokenUsage" in data:
            data["tokenUsage"] = TokenUsage.model_validate(data["tokenUsage"])
        summary = ThreadSummary.model_construct(**data)
        result[summary.thread_id] = Thread(
            summary,
            row["parent_thread_id"],
            row["project_key"],
            bool(row["worktree_flag"]),
            row["updated_at_ms"],
        )
    return result


def _delegations(connection: sqlite3.Connection, end_ms: int) -> list[Delegation]:
    return [
        Delegation(*row)
        for row in connection.execute(
            """SELECT delegation_id, parent_thread_id, child_thread_id, role,
                      started_at_ms, completed_at_ms
               FROM delegations WHERE started_at_ms IS NULL OR started_at_ms <= ?
               ORDER BY started_at_ms, delegation_id""",
            (end_ms,),
        )
    ]


def _related_threads(
    threads: dict[str, Thread], delegations: list[Delegation], active: set[str]
) -> set[str]:
    related: dict[str, set[str]] = defaultdict(set)
    links = [(event.parent, event.child) for event in delegations]
    links.extend(
        (thread.parent_id, thread.id) for thread in threads.values() if thread.parent_id
    )
    for parent, child in links:
        if parent in threads and child in threads:
            related[parent].add(child)
            related[child].add(parent)
    included = active & threads.keys()
    pending = deque(included)
    while pending:
        for thread_id in related[pending.popleft()] - included:
            included.add(thread_id)
            pending.append(thread_id)
    return included


def _read(
    connection: sqlite3.Connection,
    start: int,
    end: int,
    thread_id: str | None,
) -> Snapshot:
    connection.row_factory = sqlite3.Row
    version = connection.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if version is None or version[0] != "1":
        raise ValueError("Unsupported ingest.sqlite schema version")
    threads = _threads(connection, end)
    delegations = _delegations(connection, end)
    spans: dict[str, list[Span]] = defaultdict(list)
    query = """SELECT span_id, thread_id, kind, started_at_ms, harness, input_tokens, output_tokens,
                      cache_read_tokens, cache_write_tokens, context_total_tokens,
                      tool_name, tool_args_hash, error_hash, span_json
               FROM spans WHERE started_at_ms BETWEEN ? AND ?"""
    cursors: Iterable[sqlite3.Cursor]
    if thread_id is None:
        cursors = [
            connection.execute(query + " ORDER BY started_at_ms, span_id", (start, end))
        ]
    else:
        focus = _related_threads(threads, delegations, {thread_id})
        threads = {key: value for key, value in threads.items() if key in focus}
        cursors = (
            connection.execute(
                query + " AND thread_id = ? ORDER BY started_at_ms, span_id",
                (start, end, key),
            )
            for key in threads
        )
    for cursor in cursors:
        for row in cursor:
            if row["thread_id"] in threads:
                spans[row["thread_id"]].append(_span(row))
    transfers = [
        Transfer(*row)
        for row in connection.execute(
            """SELECT event_id, kind, source_thread_id, target_thread_id,
                      status, context_before_tokens, context_after_tokens
               FROM context_events WHERE occurred_at_ms BETWEEN ? AND ?
               ORDER BY occurred_at_ms, event_id""",
            (start, end),
        )
    ]
    guards = [
        Guard(*row)
        for row in connection.execute(
            """SELECT event_id, level, thread_id, kind FROM guard_events
               WHERE occurred_at_ms BETWEEN ? AND ? AND mode = 'ACT'
               ORDER BY occurred_at_ms, event_id""",
            (start, end),
        )
    ]
    reverts = [
        Revert(*row)
        for row in connection.execute(
            """SELECT repo_key, commit_sha, committed_at_ms FROM git_commits
               WHERE committed_at_ms BETWEEN ? AND ? AND is_revert = 1
               ORDER BY committed_at_ms, repo_key, commit_sha""",
            (start, end),
        )
    ]
    active = {thread.id for thread in threads.values() if thread.updated_at_ms >= start}
    active.update(spans)
    active.update(event.source for event in transfers)
    active.update(event.target for event in transfers if event.target is not None)
    active.update(guard.thread_id for guard in guards if guard.thread_id is not None)
    for event in delegations:
        if event.started_ms is not None and (
            event.completed_ms is None or event.completed_ms >= start
        ):
            active.update((event.parent, event.child))
    worktrees = {
        thread.id
        for thread in threads.values()
        if thread.worktree
        and (thread.summary.ended_at_ms is None or thread.summary.ended_at_ms >= start)
    }
    included = _related_threads(threads, delegations, active | worktrees)
    return Snapshot(
        {key: value for key, value in threads.items() if key in included},
        dict(spans),
        delegations,
        transfers,
        guards,
        reverts,
        active & threads.keys(),
    )


def read_snapshot(
    path: Path,
    start_ms: int,
    end_ms: int,
    *,
    thread_id: str | None = None,
) -> Snapshot:
    """Read one consistent ingest snapshot without creating or changing the database."""
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as connection:
        connection.execute("BEGIN")
        return _read(connection, start_ms, end_ms, thread_id)
