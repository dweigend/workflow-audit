import json
import sqlite3
from collections import defaultdict
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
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


# Older stores can have token usage in the wire with NULL in the SQL columns.
_TOKEN_COLUMNS = (
    ("input_tokens", "inputTokens"),
    ("output_tokens", "outputTokens"),
    ("cache_read_tokens", "cacheReadTokens"),
    ("cache_write_tokens", "cacheWriteTokens"),
)


def _trace_span(
    row: sqlite3.Row, data: dict[str, Any]
) -> tuple[TraceSpan, TokenUsage | None] | None:
    match data.get("evidence"):
        case [
            {"kind": "trace", "id": str(evidence_id), "locator": str(locator)} as trace
        ] if len(trace) == 3 and evidence_id and locator:
            pass
        case _:
            return None
    tokens = data.get("tokenUsage", {})
    if (
        "revision" in data
        or data.get("kind") != row["kind"]
        or data.get("startedAtMs") != row["started_at_ms"]
        or not isinstance(tokens, dict)
    ):
        return None

    includes_cache = tokens.get("inputIncludesCache")
    if (
        includes_cache is None
        and row["harness"] == "claude_code"
        and locator.startswith("t3:provider_turn:")
    ):
        # T3 Claude rows predating the flag recorded inclusive input.
        includes_cache = True
    wire = TraceSpan(
        row["span_id"],
        row["thread_id"],
        row["kind"],
        row["started_at_ms"],
        evidence_id,
        data.get("parentSpanId"),
        data.get("turnId"),
        data.get("requestedModel"),
        data.get("executedModel"),
        includes_cache if isinstance(includes_cache, bool) else None,
    )
    needs_usage = any(
        row[column] is None and alias in tokens for column, alias in _TOKEN_COLUMNS
    )
    return wire, TokenUsage.model_validate(tokens) if needs_usage else None


def _span(row: sqlite3.Row) -> Span:
    data = _wire_v1(row["span_json"])
    span_id = row["span_id"]
    if (
        not span_id
        or data.get("id") != span_id
        or data.get("threadId") != row["thread_id"]
    ):
        raise ValueError("Span wire IDs do not match the ingest row")

    wire: NormalizedSpan | TraceSpan
    metadata = {}
    if decoded := _trace_span(row, data):
        wire, usage = decoded
    else:
        wire = NormalizedSpan.model_validate(data)
        metadata, usage = span_metadata(wire), wire.token_usage

    token_columns = {}
    for column, _ in _TOKEN_COLUMNS:
        value = row[column]
        token_columns[column] = (
            getattr(usage, column) if value is None and usage is not None else value
        )
    return Span(
        wire,
        row["harness"],
        **token_columns,
        context_tokens=row["context_total_tokens"],
        tool_name=row["tool_name"],
        tool_args_hash=row["tool_args_hash"],
        error_hash=row["error_hash"],
        metadata=metadata,
    )


def _threads(connection: sqlite3.Connection, end_ms: int) -> dict[str, Thread]:
    rows = connection.execute(
        """SELECT thread_id, parent_thread_id, project_key, worktree_flag, updated_at_ms,
                  summary_json
           FROM threads WHERE started_at_ms <= ? ORDER BY started_at_ms, thread_id""",
        (end_ms,),
    )
    result = {}
    for thread_id, parent, project, worktree, updated, raw in rows:
        data = _wire_v1(raw)
        if not thread_id or data.get("threadId") != thread_id:
            raise ValueError("Thread summary ID does not match the ingest row")
        if "tokenUsage" in data:
            data["tokenUsage"] = TokenUsage.model_validate(data["tokenUsage"])
        summary = ThreadSummary.model_construct(**data)
        result[summary.thread_id] = Thread(
            summary, parent, project, bool(worktree), updated
        )
    return result


def _thread_links(
    threads: dict[str, Thread], delegations: list[Delegation]
) -> dict[str, set[str]]:
    related: dict[str, set[str]] = defaultdict(set)
    links = [(event.parent, event.child) for event in delegations]
    links.extend(
        (thread.parent_id, thread.id) for thread in threads.values() if thread.parent_id
    )
    for parent, child in links:
        if parent in threads and child in threads:
            related[parent].add(child)
            related[child].add(parent)
    return related


def _related_threads(links: dict[str, set[str]], included: set[str]) -> set[str]:
    pending = list(included)
    while pending:
        neighbors = links.get(pending.pop(), set()) - included
        included.update(neighbors)
        pending.extend(neighbors)
    return included


def _events[T](
    db: sqlite3.Connection, model: type[T], query: str, *parameters: int
) -> list[T]:
    return [model(*row) for row in db.execute(query, parameters)]


def _spans(
    db: sqlite3.Connection, start: int, end: int, focus: dict[str, Thread] | None
) -> Iterator[sqlite3.Row]:
    query = """SELECT span_id, thread_id, kind, started_at_ms, harness, input_tokens, output_tokens,
                      cache_read_tokens, cache_write_tokens, context_total_tokens,
                      tool_name, tool_args_hash, error_hash, span_json
               FROM spans WHERE started_at_ms BETWEEN ? AND ?"""
    order = " ORDER BY started_at_ms, span_id"
    if focus is None:
        # Keep the window scan ordered by the ingest time index.
        yield from db.execute(query + order, (start, end))
        return
    for thread_id in focus:
        yield from db.execute(
            query + " AND thread_id = ?" + order, (start, end, thread_id)
        )


def _read(
    connection: sqlite3.Connection, start: int, end: int, thread_id: str | None
) -> Snapshot:
    connection.row_factory = sqlite3.Row
    version = connection.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if version is None or version[0] != "1":
        raise ValueError("Unsupported ingest.sqlite schema version")
    threads = _threads(connection, end)
    delegations = _events(
        connection,
        Delegation,
        """SELECT delegation_id, parent_thread_id, child_thread_id, role,
                  started_at_ms, completed_at_ms
           FROM delegations WHERE started_at_ms IS NULL OR started_at_ms <= ?
           ORDER BY started_at_ms, delegation_id""",
        end,
    )
    links = _thread_links(threads, delegations)
    if thread_id is not None:
        focus = _related_threads(links, {thread_id} & threads.keys())
        threads = {key: value for key, value in threads.items() if key in focus}
    spans: dict[str, list[Span]] = defaultdict(list)
    for row in _spans(
        connection, start, end, threads if thread_id is not None else None
    ):
        key = row["thread_id"]
        if key in threads:
            spans[key].append(_span(row))
    window = (start, end)
    transfers = _events(
        connection,
        Transfer,
        """SELECT event_id, kind, source_thread_id, target_thread_id,
                  status, context_before_tokens, context_after_tokens
           FROM context_events WHERE occurred_at_ms BETWEEN ? AND ?
           ORDER BY occurred_at_ms, event_id""",
        *window,
    )
    guards = _events(
        connection,
        Guard,
        """SELECT event_id, level, thread_id, kind FROM guard_events
           WHERE occurred_at_ms BETWEEN ? AND ? AND mode = 'ACT'
           ORDER BY occurred_at_ms, event_id""",
        *window,
    )
    reverts = _events(
        connection,
        Revert,
        """SELECT repo_key, commit_sha, committed_at_ms FROM git_commits
           WHERE committed_at_ms BETWEEN ? AND ? AND is_revert = 1
           ORDER BY committed_at_ms, repo_key, commit_sha""",
        *window,
    )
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
    included = _related_threads(links, (active | worktrees) & threads.keys())
    return Snapshot(
        {key: value for key, value in threads.items() if key in included},
        dict(spans),
        delegations,
        transfers,
        guards,
        reverts,
        active & threads.keys(),
    )


@contextmanager
def _read_transaction(path: Path) -> Generator[sqlite3.Connection]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        yield db


def read_snapshot(
    path: Path,
    start_ms: int,
    end_ms: int,
    *,
    thread_id: str | None = None,
) -> Snapshot:
    """Read one consistent ingest snapshot without creating or changing the database."""
    with _read_transaction(path) as connection:
        return _read(connection, start_ms, end_ms, thread_id)
