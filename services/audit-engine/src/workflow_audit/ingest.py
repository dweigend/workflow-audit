import sqlite3
from collections import defaultdict, deque
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

from workflow_audit_contracts import NormalizedSpan, ThreadSummary

from .telemetry import (
    Delegation,
    Guard,
    Revert,
    Snapshot,
    Span,
    Thread,
    Transfer,
    span_metadata,
)


def _span(row: sqlite3.Row) -> Span:
    wire = NormalizedSpan.model_validate_json(row["span_json"])
    if wire.id != row["span_id"] or wire.thread_id != row["thread_id"]:
        raise ValueError("Span wire IDs do not match the ingest row")
    usage = wire.token_usage

    def tokens(column: str, fallback: int | None) -> int | None:
        value = row[column]
        return fallback if value is None else value

    return Span(
        wire=wire,
        harness=row["harness"],
        input_tokens=tokens("input_tokens", usage.input_tokens if usage else None),
        output_tokens=tokens("output_tokens", usage.output_tokens if usage else None),
        cache_read_tokens=tokens(
            "cache_read_tokens", usage.cache_read_tokens if usage else None
        ),
        cache_write_tokens=tokens(
            "cache_write_tokens", usage.cache_write_tokens if usage else None
        ),
        context_tokens=row["context_total_tokens"],
        tool_name=row["tool_name"],
        tool_args_hash=row["tool_args_hash"],
        error_hash=row["error_hash"],
        metadata=span_metadata(wire),
    )


def _threads(connection: sqlite3.Connection, end_ms: int) -> dict[str, Thread]:
    result = {}
    for row in connection.execute(
        "SELECT * FROM threads WHERE started_at_ms <= ? ORDER BY started_at_ms, thread_id",
        (end_ms,),
    ):
        summary = ThreadSummary.model_validate_json(row["summary_json"])
        if summary.thread_id != row["thread_id"]:
            raise ValueError("Thread summary ID does not match the ingest row")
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
    query = "SELECT * FROM spans WHERE started_at_ms BETWEEN ? AND ?"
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
