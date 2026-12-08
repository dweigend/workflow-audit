from ._store import Span, Store
from ._values import (
    TOKEN_COLUMNS,
    Record,
    count,
    digest,
    encode,
    iso_ms,
    populated,
    string,
    usage,
)

_HARNESSES = {"claudeAgent": "claude_code", "gemini": "antigravity"}
_KINDS = {
    "command_execution": "tool",
    "dynamic_tool": "tool",
    "web_search": "tool",
    "file_search": "tool",
    "user_message": "user",
    "subagent": "delegate",
}


def _harness(row: Record) -> str:
    provider = (
        string(row.get("harness"))
        or string(row.get("provider_harness"))
        or string(row.get("run_harness"))
        or string(row.get("thread_harness"))
        or "unknown"
    )
    return _HARNESSES.get(provider, provider)


def _span_id(store: Store, kind: str, native_id: object) -> str:
    return digest([store.source_id, kind, native_id])


def thread(store: Store, row: Record) -> None:
    thread_id = string(row["native_id"])
    at = iso_ms(row["at"])
    if thread_id is None or at is None:
        return
    store.thread(
        thread_id,
        _harness(row),
        iso_ms(row["created_at"]) or at,
        at,
        title=string(row["title"]),
        project_key=string(row["project_id"]),
        ended_ms=iso_ms(row["deleted_at"]) or iso_ms(row["archived_at"]),
        worktree=bool(row["worktree"]),
        authoritative=True,
    )

    store.db.execute(
        """UPDATE threads SET parent_thread_id=(
               SELECT parent_thread_id FROM delegations WHERE child_thread_id=?
               ORDER BY started_at_ms DESC, delegation_id LIMIT 1
           ) WHERE thread_id=? AND source_id=? AND parent_thread_id IS NULL""",
        (thread_id, thread_id, store.source_id),
    )


def run(store: Store, row: Record) -> None:
    _write_span(
        store,
        row,
        "run",
        "run",
        start_key="requested_at",
        requested_model=string(row["requested_model"]),
    )


def provider_turn(store: Store, row: Record) -> None:
    status = row["usage_status"]
    tokens = usage(row, TOKEN_COLUMNS) if status != "unavailable" else {}
    if not tokens and status not in ("unavailable", "partial", "complete"):
        tokens = usage(row, {k: f"context_{v}" for k, v in TOKEN_COLUMNS.items()})
    if "inputTokens" in tokens and _harness(row) == "claude_code":
        tokens["inputIncludesCache"] = True
    turn_id = string(row["native_id"])
    _write_span(
        store,
        row,
        "provider_turn",
        "llm",
        turn_id=turn_id,
        requested_model=string(row.get("requested_model")),
        executed_model=string(row["executed_model"]),
        tokens=tokens,
        context_total_tokens=count(row["context_total_tokens"]),
    )


def item(store: Store, row: Record) -> None:
    native_kind = string(row["type"])
    if native_kind is None:
        return
    parent = string(row["parent_item_id"])
    status = string(row["status"])
    _write_span(
        store,
        row,
        "turn_item",
        _KINDS.get(native_kind, native_kind),
        parent_id=_span_id(store, "turn_item", parent) if parent else None,
        turn_id=string(row["provider_turn_id"]),
        tool_name=string(row["tool_name"]),
        error_hash=digest(status) if status in ("error", "failed") else None,
    )


def _write_span(
    store: Store,
    row: Record,
    table: str,
    kind: str,
    *,
    start_key: str = "started_at",
    parent_id: str | None = None,
    turn_id: str | None = None,
    requested_model: str | None = None,
    executed_model: str | None = None,
    tokens: Record | None = None,
    context_total_tokens: int | None = None,
    tool_name: str | None = None,
    error_hash: str | None = None,
) -> None:
    native_id = string(row["native_id"])
    thread_id = string(row["thread_id"])
    started = iso_ms(row.get(start_key))
    ended = iso_ms(row.get("completed_at"))
    observed = iso_ms(row["at"])
    if started is None:
        started = ended if ended is not None else observed
    if native_id is None or thread_id is None or started is None:
        return
    duration = ended - started if ended is not None and ended >= started else None
    store.span(
        Span(
            _span_id(store, table, native_id),
            thread_id,
            _harness(row),
            kind,
            started,
            f"t3:{table}:{native_id}",
            parent_id=parent_id,
            turn_id=turn_id,
            duration_ms=duration,
            executed_model=executed_model,
            requested_model=requested_model,
            tokens=tokens,
            context_total_tokens=context_total_tokens,
            tool_name=tool_name,
            error_hash=error_hash,
        )
    )


def delegation(store: Store, row: Record) -> None:
    parent, child = string(row["thread_id"]), string(row["child_thread_id"])
    if parent is None or child is None:
        return
    store.db.execute(
        """INSERT INTO delegations VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(delegation_id) DO UPDATE SET parent_thread_id=excluded.parent_thread_id,
             child_thread_id=excluded.child_thread_id, origin=excluded.origin, role=excluded.role,
             status=excluded.status, started_at_ms=excluded.started_at_ms,
             completed_at_ms=excluded.completed_at_ms""",
        (
            _span_id(store, "delegation", row["native_id"]),
            parent,
            child,
            string(row["origin"]),
            string(row["role"]),
            string(row["status"]),
            iso_ms(row["started_at"]),
            iso_ms(row["completed_at"]),
        ),
    )
    store.db.execute(
        "UPDATE threads SET parent_thread_id=? WHERE thread_id=? AND source_id=?",
        (parent, child, store.source_id),
    )


def context(store: Store, row: Record, *, handoff: bool) -> None:
    parent = string(row["source_thread_id"])
    at = iso_ms(row["at"])
    if parent is None or at is None:
        return
    kind = "context_handoff" if handoff else "context_transfer"
    target = string(row.get("provider_thread" if handoff else "target_thread_id"))
    strategy, status = string(row["strategy"]), string(row["status"])
    before, after = (
        count(row["context_before_tokens"]),
        count(row["context_after_tokens"]),
    )
    payload = populated(
        {
            "kind": kind,
            "sourceThreadId": parent,
            "targetThreadId": target,
            "strategy": strategy,
            "status": status,
            "occurredAtMs": at,
            "contextBeforeTokens": before,
            "contextAfterTokens": after,
            "sourceProvider": string(row.get("source_provider")),
            "targetProvider": string(row.get("target_provider"))
            or string(row.get("provider_harness")),
        }
    )
    store.db.execute(
        """INSERT INTO context_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(event_id) DO UPDATE SET target_thread_id=excluded.target_thread_id,
             strategy=excluded.strategy, status=excluded.status, occurred_at_ms=excluded.occurred_at_ms,
             context_before_tokens=excluded.context_before_tokens,
             context_after_tokens=excluded.context_after_tokens, payload_json=excluded.payload_json""",
        (
            _span_id(store, kind, row["native_id"]),
            kind,
            parent,
            target,
            strategy,
            status,
            at,
            before,
            after,
            encode(payload),
        ),
    )
