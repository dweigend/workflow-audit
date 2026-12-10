import re
import sqlite3
from dataclasses import replace

from . import _values as v
from ._extract import (
    command_text,
    is_verify_command,
    output_text,
    result_exit_code,
    tool_path,
)
from ._recording import ToolCompletion, ToolFiles
from ._store import Span, Store, replace_columns, upsert
from ._t3_queries import text
from ._values import Record
from ._workspace import repo_key, workspace_hash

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
    keys = ("harness", "provider_harness", "run_harness", "thread_harness")
    provider = next(
        (name for key in keys if (name := v.string(row.get(key)))), "unknown"
    )
    return _HARNESSES.get(provider, provider)


def _span_id(store: Store, kind: str, native_id: object) -> str:
    return v.digest([store.source_id, kind, native_id])


def thread(store: Store, row: Record) -> None:
    thread_id = v.string(row["native_id"])
    at = v.iso_ms(row["at"])
    if thread_id is None or at is None:
        return
    project_root = v.string(row.get("workspace_root"))
    root = v.string(row.get("worktree_path")) or project_root
    repository = (repo_key(root) if root else None) or (
        repo_key(project_root) if project_root else None
    )
    store.thread(
        thread_id,
        _harness(row),
        v.iso_ms(row["created_at"]) or at,
        at,
        title=v.string(row["title"]),
        project_key=v.string(row["project_id"]),
        branch=v.string(row.get("branch")),
        project_name=v.string(row.get("project_name")),
        ended_ms=v.iso_ms(row["deleted_at"]) or v.iso_ms(row["archived_at"]),
        worktree=bool(row["worktree"]),
        authoritative=True,
        workspace_root_hash=workspace_hash(root) if root else None,
        repo_key=repository,
    )

    store.db.execute(
        """UPDATE threads SET parent_thread_id=(
               SELECT parent_thread_id FROM delegations WHERE child_thread_id=?
               ORDER BY started_at_ms DESC, delegation_id LIMIT 1
           ) WHERE thread_id=? AND source_id=? AND parent_thread_id IS NULL""",
        (thread_id, thread_id, store.source_id),
    )


def provider_thread(store: Store, row: Record) -> None:
    native, thread_id = (
        v.string(row.get("native_session_id")),
        v.string(row["thread_id"]),
    )
    at = v.iso_ms(row["at"])
    harness = _harness(row)
    default = v.string(row.get("thread_harness"))
    if (
        native
        and thread_id
        and at is not None
        and (default is None or _HARNESSES.get(default, default) == harness)
    ):
        store.thread(thread_id, harness, at, at, native_session_id=native)


def _payload(row: Record) -> Record:
    raw = row.get("payload_json")
    return v.read_object(raw) if isinstance(raw, (str, bytes)) else {}


def run(store: Store, row: Record) -> None:
    preparation = v.obj(_payload(row).get("workspacePreparation"))
    strategy = v.string(preparation.get("type"))
    if span := _span(store, row, "run", "run", "requested_at"):
        store.span(replace(span, requested_model=v.string(row["requested_model"])))
        at = v.iso_ms(row["at"])
        if at is not None and strategy in {"root", "worktree", "existing_worktree"}:
            store.thread(
                span.thread_id,
                span.harness,
                at,
                at,
                worktree_strategy=strategy,
                worktree_trigger="workspace_preparation",
            )


def provider_turn(store: Store, row: Record) -> None:
    status = row["usage_status"]
    tokens = v.usage(row, v.TOKEN_COLUMNS) if status != "unavailable" else {}
    if not tokens and status not in ("unavailable", "partial", "complete"):
        tokens = v.usage(row, {k: f"context_{v}" for k, v in v.TOKEN_COLUMNS.items()})
    if "inputTokens" in tokens and _harness(row) == "claude_code":
        tokens["inputIncludesCache"] = True
    provider_thread(store, row)
    if span := _span(store, row, "provider_turn", "llm"):
        context = v.count(row["context_total_tokens"])
        store.span(
            replace(
                span,
                requested_model=v.string(row.get("requested_model")),
                executed_model=v.string(row["executed_model"]),
                tokens=tokens,
                context_total_tokens=context,
            )
        )


def item(store: Store, row: Record) -> None:
    native_kind = v.string(row["type"])
    if native_kind is None:
        return
    span = _span(store, row, "turn_item", _KINDS.get(native_kind, native_kind))
    if span is None:
        return
    parent = v.string(row["parent_item_id"])
    status = v.string(row["status"])
    payload = _payload(row)
    result = v.obj(payload.get("output"))
    body = output_text(payload.get("output"))
    args = payload.get("input")
    tool_name = v.string(row["tool_name"])
    if native_kind == "command_execution" and tool_name is None:
        tool_name = native_kind
    error = v.obj(result.get("error")) or v.obj(payload.get("error"))
    marked = v.obj(result.get("_meta")).get("website.effect/toolError")
    failed = (
        status in {"error", "failed"} or bool(marked) or result.get("isError") is True
    )
    code = result_exit_code(body if failed else None, payload.get("exitCode"))
    detail = output_text(error) or output_text(payload.get("error")) or body
    completion = ToolCompletion(
        body, code, failed or code not in (0, None), detail, v.string(error.get("_tag"))
    )
    shell_tool = native_kind == "command_execution" or tool_name in {
        "Bash",
        "exec_command",
        "run_command",
    }
    verify = (
        shell_tool and span.kind == "tool" and is_verify_command(command_text(args))
    )
    parent_id = _span_id(store, "turn_item", parent) if parent else None
    store.span(
        replace(
            span,
            parent_id=parent_id,
            tool_name=tool_name,
            is_verify=verify,
            tool_args_hash=v.digest(args) if args is not None else None,
            error_hash=completion.error_hash,
            exit_code=code,
            **completion.fields,
        )
    )
    _item_files(_tool_files(store, span, row), row, payload)


def _tool_files(store: Store, span: Span, row: Record) -> ToolFiles:
    root = v.string(row.get("worktree_path")) or v.string(row.get("workspace_root"))
    return ToolFiles(store, span.id, span.thread_id, root)


def _item_files(files: ToolFiles, row: Record, payload: Record) -> None:
    if row["type"] == "file_change":
        _file_changes(files, payload)
    elif row["type"] == "dynamic_tool":
        args = v.obj(payload.get("input"))
        name = v.string(row["tool_name"])
        if name == "Read" and (path := tool_path(args)):
            files.record(path, "read")
    elif row["type"] == "command_execution" and (
        command := v.string(payload.get("input"))
    ):
        files.command(command, _harness(row), v.iso_ms(row["at"]))


def _file_changes(files: ToolFiles, payload: Record) -> None:
    changes = [v.obj(change) for change in v.array(payload.get("changes"))]
    primary = v.string(payload.get("fileName"))
    patch = v.string(payload.get("diffStr"))
    if not changes and primary:
        changes = [{"path": primary}]
    for change in changes:
        path = v.string(change.get("path"))
        if path:
            operation = str(change.get("operation"))
            op = {"add": "write", "delete": "delete"}.get(operation, "edit")
            per_file = v.string(change.get("diffStr")) or (
                patch if len(changes) == 1 else None
            )
            files.patch(path, op, per_file)


_CHECKPOINT_OPS = {
    "added": "write",
    "add": "write",
    "deleted": "delete",
    "delete": "delete",
}


def checkpoint(store: Store, row: Record) -> None:
    files = v.array(_payload(row).get("files"))
    if not files or (span := _span(store, row, "checkpoint", "checkpoint")) is None:
        return
    run_id = v.string(row["run_id"])
    parent_id = _span_id(store, "run", run_id) if run_id else None
    if parent_id and store.has_span(parent_id):
        span = replace(span, parent_id=parent_id)
    store.span(span)
    ops = _tool_files(store, span, row)
    for value in files:
        entry = v.obj(value)
        if path := v.string(entry.get("path")):
            op = _CHECKPOINT_OPS.get(str(entry.get("kind")), "edit")
            rel_stats = (
                v.count(entry.get("additions")),
                v.count(entry.get("deletions")),
                None,
            )
            ops.record(path, op, rel_stats)


def _span(
    store: Store, row: Record, table: str, kind: str, start_key: str = "started_at"
) -> Span | None:
    native_id = v.string(row["native_id"])
    thread_id = v.string(row["thread_id"])
    started = v.iso_ms(row.get(start_key))
    ended = v.iso_ms(row.get("completed_at"))
    observed = v.iso_ms(row["at"])
    if started is None:
        started = ended if ended is not None else observed
    if native_id is None or thread_id is None or started is None:
        return None
    duration = ended - started if ended is not None and ended >= started else None
    return Span(
        _span_id(store, table, native_id),
        thread_id,
        _harness(row),
        kind,
        started,
        duration_ms=duration,
    )


def delegation(store: Store, row: Record) -> None:
    parent, child = v.string(row["thread_id"]), v.string(row["child_thread_id"])
    if parent is None or child is None:
        return
    record: Record = {
        "delegation_id": _span_id(store, "delegation", row["native_id"]),
        "parent_thread_id": parent,
        "child_thread_id": child,
        "origin": v.string(row["origin"]),
        "role": v.string(row["role"]),
        "status": v.string(row["status"]),
        "started_at_ms": v.iso_ms(row["started_at"]),
        "completed_at_ms": v.iso_ms(row["completed_at"]),
    }
    key = "delegation_id"
    store.db.execute(
        upsert("delegations", key, record, replace_columns(record, key)), record
    )
    store.db.execute(
        "UPDATE threads SET parent_thread_id=? WHERE thread_id=? AND source_id=?",
        (parent, child, store.source_id),
    )


_REVIEW = re.compile(
    r"\b(?:review\w*|council|read[- ]only|prüf\w*|audit)\b", re.IGNORECASE
)
_BUILDER = re.compile(
    r"\b(?:fix(?:es|er|ing)?|beheb\w*|builder)\b|^\W*implement\w*\b", re.IGNORECASE
)
_BLOCKER_OPEN = re.compile(
    r"\bBlocker offen[*_\x60]*\s*:[ *_\x60]*(ja|nein)\b(?![/\x60])", re.IGNORECASE
)
_CLEAN_TOKENS = frozenset(
    [
        "NO BLOCKERS",
        "NO BLOCKER",
        "KEINE BLOCKER",
        "CLEAN",
        "SHIP",
        "APPROVED",
        "APPROVE",
        "PASS",
        "FREIGABE",
    ]
)
_VERDICT_WORDS = (
    "NO BLOCKERS|NO BLOCKER|KEINE BLOCKER|PASS_WITH_FIXES|CHANGES_REQUESTED|"
    "LOCAL FIXES|APPROVED|APPROVE|FREIGABE|REJECTED|CHANGES|BLOCKED|REJECT|"
    "CLEAN|SHIP|PASS|STOP|FAIL"
)
_LABELED_VERDICT = re.compile(
    r"(?:^|[|/\n])[ \t#>*_\x60-]*"
    r"(?:verdict|status|result|urteil|ergebnis|gesamturteil|state)"
    rf"[*_\x60]*[ \t]*[:|=][ \t*_\x60]*({_VERDICT_WORDS})\b",
    re.IGNORECASE,
)
_VERDICT = re.compile(
    rf"^[ \t#>*_\x60|-]*({_VERDICT_WORDS})\b",
    re.MULTILINE,
)
_INLINE_VERDICT = re.compile(
    r"\b(NO BLOCKERS|PASS_WITH_FIXES|CHANGES_REQUESTED|LOCAL FIXES|APPROVED|CLEAN|SHIP|STOP|BLOCKED|FAIL|REJECTED)\b"
)
_ZERO_BLOCKERS = re.compile(
    r"\b(?:keine\s+(?:offenen\s+)?blocker\b|no\s+(?:open\s+)?blockers?\b|blocker[*_\x60]*\s*[:=]\s*0\b)",
    re.IGNORECASE,
)
_SCORE = re.compile(r"(?<![-\d.,])\b(\d+(?:[.,]\d+)?)\s*/\s*10\b")
_LABELED_SCORE = re.compile(
    r"(?:^|[|/\n])[ \t#>*_\x60-]*SCORE[*_\x60]*[ \t]*[:=][ \t*_\x60]*(\d+(?:[.,]\d+)?)\b",
    re.IGNORECASE,
)
_NUMBERED_BLOCKER = re.compile(r"^([ \t]*)\d+[.)][ \t]+\S", re.MULTILINE)
_REVIEW_ROLES = frozenset(
    [
        "review",
        "reviewer",
        "council",
        "review_interview",
        "code_review",
        "read_only",
        "read-only",
    ]
)
_BUILDER_ROLES = frozenset(
    ["implement", "implementation", "implementer", "worker", "builder", "fixer"]
)


def _review_result(
    body: str, *, identified: bool
) -> tuple[str, float | None, int | None]:
    opened = _BLOCKER_OPEN.search(body)
    declared = _LABELED_VERDICT.search(body) or _VERDICT.search(body)
    if declared is None and identified:
        markers = {m.upper() for m in _INLINE_VERDICT.findall(body)}
        if len(markers) == 1:
            declared = _INLINE_VERDICT.search(body)
    verdict = "other"
    blockers = None
    if opened and opened[1].lower() == "ja":
        verdict = "blocker"
        # Count the top-level list immediately below the verdict heading.
        section = re.split(
            r"\n\s*(?:#{1,6}\s|\*\*[^\n]+?\*\*\s*:?)", body[opened.end() :], maxsplit=1
        )[0]
        items = [len(item.expandtabs()) for item in _NUMBERED_BLOCKER.findall(section)]
        if items:
            blockers = items.count(min(items))
    elif opened or (declared and declared[1].upper() in _CLEAN_TOKENS):
        verdict, blockers = "clean", 0
    elif declared:
        verdict = "blocker"
    elif _ZERO_BLOCKERS.search(body):
        verdict, blockers = "clean", 0
    scores = (
        float(match[1].replace(",", "."))
        for pattern in (_SCORE, _LABELED_SCORE)
        for match in pattern.finditer(body)
    )
    return (
        verdict,
        next((score for score in scores if 0 <= score <= 10), None),
        blockers,
    )


def _review_model(db: sqlite3.Connection, thread_id: str, before_ms: int) -> str | None:
    row = db.execute(
        """SELECT coalesce(nullif(executed_model,''),nullif(requested_model,''))
           FROM spans WHERE thread_id=? AND kind IN ('llm','run') AND started_at_ms<=?
             AND coalesce(nullif(executed_model,''),nullif(requested_model,'')) IS NOT NULL
           ORDER BY kind='llm' DESC,started_at_ms DESC,span_id LIMIT 1""",
        (thread_id, before_ms),
    ).fetchone()
    return row[0] if row else None


def _review_implementer(db: sqlite3.Connection, parent: str, started_ms: int) -> str:
    row = db.execute(
        """SELECT d.child_thread_id FROM delegations d
           WHERE d.parent_thread_id=? AND d.started_at_ms<=?
             AND (lower(d.role) IN ('implement','implementation','implementer','worker')
                  OR EXISTS (SELECT 1 FROM span_file_ops f JOIN spans s USING(span_id)
                             WHERE f.thread_id=d.child_thread_id AND f.op<>'read'
                               AND s.kind<>'checkpoint' AND s.started_at_ms<=?))
           ORDER BY d.started_at_ms DESC,d.child_thread_id LIMIT 1""",
        (parent, started_ms, started_ms),
    ).fetchone()
    return row[0] if row else parent


def review_outcomes(store: Store, source: sqlite3.Connection, messages: str) -> None:
    columns = {row[1] for row in source.execute(f"PRAGMA table_info({messages})")}
    if not {"thread_id", "role", "message_id", "created_at", "payload_json"} <= columns:
        return
    db = store.db
    delegates = db.execute(
        """WITH native_writers AS MATERIALIZED (
             SELECT DISTINCT t.harness,t.native_session_id
             FROM threads t WHERE t.source_id<>? AND t.native_session_id IS NOT NULL
               AND EXISTS (SELECT 1 FROM span_file_ops f JOIN spans s USING(span_id)
                           WHERE f.thread_id=t.thread_id AND f.op<>'read'
                             AND s.kind<>'checkpoint')
           ), latest AS (
             SELECT d.*,t.title,t.started_at_ms AS thread_start,
                    t.harness,t.native_session_id,
                    row_number() OVER (PARTITION BY child_thread_id
                        ORDER BY d.started_at_ms DESC,delegation_id DESC) AS position
             FROM threads t JOIN delegations d ON d.child_thread_id=t.thread_id
             WHERE t.source_id=?
           )
           SELECT * FROM latest WHERE position=1 AND status='completed'
             AND NOT EXISTS (SELECT 1 FROM native_writers w
                             WHERE w.harness=latest.harness AND w.native_session_id=latest.native_session_id)
             AND NOT EXISTS (SELECT 1 FROM span_file_ops f JOIN spans s USING(span_id)
                             WHERE f.thread_id=child_thread_id AND f.op<>'read'
                               AND s.kind<>'checkpoint')
           ORDER BY parent_thread_id,coalesce(started_at_ms,thread_start),child_thread_id""",
        (store.source_id, store.source_id),
    )
    db.execute(
        "DELETE FROM review_outcomes WHERE thread_id IN (SELECT thread_id FROM threads WHERE source_id=?)",
        (store.source_id,),
    )
    for delegate in delegates:
        title = delegate["title"] or ""
        role = (delegate["role"] or "").lower()
        if _BUILDER.search(title) or role in _BUILDER_ROLES:
            continue
        child, parent = delegate["child_thread_id"], delegate["parent_thread_id"]
        row = source.execute(
            f"""SELECT {text("text")}, created_at FROM {messages} p
                WHERE thread_id=? AND role='assistant'
                ORDER BY created_at DESC,message_id DESC LIMIT 1""",
            (child,),
        ).fetchone()
        if not row or not (body := v.string(row[0])):
            continue
        identified = role in _REVIEW_ROLES or bool(_REVIEW.search(title))
        verdict, score, blockers = _review_result(body, identified=identified)
        if not identified and verdict == "other":
            continue
        started = delegate["started_at_ms"] or delegate["thread_start"]
        completed = delegate["completed_at_ms"] or v.iso_ms(row[1])
        db.execute(
            """INSERT INTO review_outcomes (
                 thread_id,parent_thread_id,reviewer_model,implementer_model,
                 verdict,score_10,blocker_count,started_at_ms,completed_at_ms
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                child,
                parent,
                _review_model(db, child, completed or started),
                _review_model(db, _review_implementer(db, parent, started), started),
                verdict,
                score,
                blockers,
                started,
                completed,
            ),
        )


def context(store: Store, row: Record, *, handoff: bool) -> None:
    parent = v.string(row["source_thread_id"])
    at = v.iso_ms(row["at"])
    if parent is None or at is None:
        return
    kind = "context_handoff" if handoff else "context_transfer"
    target = v.string(row.get("provider_thread" if handoff else "target_thread_id"))
    strategy, status = v.string(row["strategy"]), v.string(row["status"])
    before, after = (
        v.count(row["context_before_tokens"]),
        v.count(row["context_after_tokens"]),
    )
    payload: Record = {
        "kind": kind,
        "sourceThreadId": parent,
        "targetThreadId": target,
        "strategy": strategy,
        "status": status,
        "occurredAtMs": at,
        "contextBeforeTokens": before,
        "contextAfterTokens": after,
    }
    payload["sourceProvider"] = v.string(row.get("source_provider"))
    payload["targetProvider"] = v.string(row.get("target_provider")) or v.string(
        row.get("provider_harness")
    )
    record: Record = {
        "event_id": _span_id(store, kind, row["native_id"]),
        "kind": kind,
        "source_thread_id": parent,
        "target_thread_id": target,
        "strategy": strategy,
        "status": status,
        "occurred_at_ms": at,
        "context_before_tokens": before,
        "context_after_tokens": after,
        "payload_json": v.encode(v.populated(payload)),
    }
    updates = replace_columns(record, "event_id", "kind", "source_thread_id")
    store.db.execute(upsert("context_events", "event_id", record, updates), record)
