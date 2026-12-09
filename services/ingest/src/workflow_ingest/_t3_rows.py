import re
import sqlite3
from collections import Counter
from pathlib import PurePosixPath

from ._extract import (
    ResultFields,
    command_reads,
    diff_stats_and_hash,
    is_worktree_command,
    normalize_error_hash,
    output_text,
    result_exit_code,
    result_fields,
    tool_path,
)
from ._git import lane_command
from ._store import Span, Store
from ._t3_queries import text
from ._values import (
    TOKEN_COLUMNS,
    Record,
    array,
    count,
    digest,
    encode,
    iso_ms,
    obj,
    populated,
    read_object,
    string,
    usage,
)
from ._workspace import workspace_hash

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
        branch=string(row.get("branch")),
        project_name=string(row.get("project_name")),
        ended_ms=iso_ms(row["deleted_at"]) or iso_ms(row["archived_at"]),
        worktree=bool(row["worktree"]),
        authoritative=True,
        workspace_root_hash=workspace_hash(root)
        if (root := string(row.get("workspace_root")))
        else None,
    )

    store.db.execute(
        """UPDATE threads SET parent_thread_id=(
               SELECT parent_thread_id FROM delegations WHERE child_thread_id=?
               ORDER BY started_at_ms DESC, delegation_id LIMIT 1
           ) WHERE thread_id=? AND source_id=? AND parent_thread_id IS NULL""",
        (thread_id, thread_id, store.source_id),
    )


def provider_thread(store: Store, row: Record) -> None:
    native = string(row["native_session_id"])
    if native is None or not _matches_thread_provider(row):
        return
    if (thread_id := string(row["thread_id"])) and (
        at := iso_ms(row["at"])
    ) is not None:
        store.thread(thread_id, _harness(row), at, at, native_session_id=native)


def _matches_thread_provider(row: Record) -> bool:
    default = string(row.get("thread_harness"))
    return default is None or _HARNESSES.get(default, default) == _harness(row)


def _payload(row: Record) -> Record:
    raw = row.get("payload_json")
    return read_object(raw) if isinstance(raw, (str, bytes)) else {}


def run(store: Store, row: Record) -> None:
    preparation = obj(_payload(row).get("workspacePreparation"))
    strategy = string(preparation.get("type"))
    if strategy in {"root", "worktree", "existing_worktree"}:
        thread_id = string(row["thread_id"])
        at = iso_ms(row["at"])
        if thread_id and at is not None:
            store.thread(
                thread_id,
                _harness(row),
                at,
                at,
                worktree_strategy=strategy,
                worktree_trigger="workspace_preparation",
            )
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
    if (
        (session := string(row.get("native_session_id")))
        and _matches_thread_provider(row)
        and (thread_id := string(row["thread_id"]))
        and (at := iso_ms(row["at"])) is not None
    ):
        store.thread(thread_id, _harness(row), at, at, native_session_id=session)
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
    payload = _payload(row)
    result = payload.get("output")
    body = output_text(result)
    args = payload.get("input")
    tool_name = string(row["tool_name"])
    if native_kind == "command_execution":
        tool_name = tool_name or "command_execution"
    error = obj(obj(result).get("error")) or obj(payload.get("error"))
    marked = obj(obj(result).get("_meta")).get("website.effect/toolError")
    failed = (
        status in {"error", "failed"}
        or bool(marked)
        or obj(result).get("isError") is True
    )
    code = result_exit_code(body if failed else None, payload.get("exitCode"))
    detail = output_text(error) or output_text(payload.get("error")) or body
    lane_detail = None
    if (
        native_kind == "command_execution"
        and status == "completed"
        and not failed
        and code in (None, 0)
        and (command := string(args))
        and (root := string(row.get("workspace_root")))
    ):
        cwd = string(payload.get("cwd")) or string(row.get("worktree_path")) or root
        lane_detail = lane_command(command, root, cwd)
    span_id = _write_span(
        store,
        row,
        "turn_item",
        _KINDS.get(native_kind, native_kind),
        parent_id=_span_id(store, "turn_item", parent) if parent else None,
        turn_id=string(row["provider_turn_id"]),
        tool_name=tool_name,
        tool_args_hash=digest(args) if args is not None else None,
        error_hash=normalize_error_hash(detail, code, string(error.get("_tag")))
        if failed or code not in (0, None)
        else None,
        exit_code=code,
        result=result_fields(body),
        trace_detail=lane_detail,
    )
    thread_id = string(row["thread_id"])
    if span_id and thread_id:
        _item_files(store, row, thread_id, span_id, payload, failed)


def _item_files(
    store: Store,
    row: Record,
    thread_id: str,
    span_id: str,
    payload: Record,
    failed: bool,
) -> None:
    root = string(row.get("worktree_path")) or string(row.get("workspace_root"))
    if row["type"] == "file_change":
        _file_changes(store, span_id, thread_id, root, payload)
    elif row["type"] == "dynamic_tool":
        args = obj(payload.get("input"))
        name = string(row["tool_name"])
        result = obj(payload.get("output"))
        if name == "Read" and (path := tool_path(args)):
            store.file_op(span_id, thread_id, path, "read", root)
            if (
                not failed
                and "output" in payload
                and PurePosixPath(path).name == "SKILL.md"
            ):
                store.provenance(
                    thread_id, _harness(row), loaded=[PurePosixPath(path).parent.name]
                )
        elif (
            name == "Skill"
            and not failed
            and result.get("success") is True
            and (
                skill := string(result.get("commandName")) or string(args.get("skill"))
            )
        ):
            store.provenance(
                thread_id, _harness(row), loaded=[PurePosixPath(skill).name]
            )
    elif row["type"] == "command_execution" and (
        command := string(payload.get("input"))
    ):
        store.clear_file_ops(span_id, "read")
        for path in command_reads(command):
            store.file_op(span_id, thread_id, path, "read", root)
        if is_worktree_command(command) and (at := iso_ms(row["at"])) is not None:
            store.thread(
                thread_id, _harness(row), at, at, worktree_trigger="git_worktree_add"
            )


def _file_changes(
    store: Store, span_id: str, thread_id: str, root: str | None, payload: Record
) -> None:
    changes = [obj(change) for change in array(payload.get("changes"))]
    primary = string(payload.get("fileName"))
    patch = string(payload.get("diffStr"))
    if not changes and primary:
        changes = [{"path": primary}]
    for change in changes:
        path = string(change.get("path"))
        if path:
            operation = str(change.get("operation"))
            op = {"add": "write", "delete": "delete"}.get(operation, "edit")
            per_file = string(change.get("diffStr")) or (
                patch if len(changes) == 1 else None
            )
            store.file_op(
                span_id,
                thread_id,
                path,
                op,
                root,
                diff_stats_and_hash(per_file) if per_file else None,
            )


def checkpoint(store: Store, row: Record) -> None:
    files = array(_payload(row).get("files"))
    thread_id = string(row["thread_id"])
    if not files or not thread_id:
        return
    run_id = string(row["run_id"])
    parent_id = _span_id(store, "run", run_id) if run_id else None
    span_id = _write_span(
        store,
        row,
        "checkpoint",
        "checkpoint",
        parent_id=parent_id if parent_id and store.has_span(parent_id) else None,
    )
    if span_id is None:
        return
    root = string(row.get("worktree_path")) or string(row.get("workspace_root"))
    for value in files:
        entry = obj(value)
        if path := string(entry.get("path")):
            op = {
                "added": "write",
                "deleted": "delete",
                "add": "write",
                "delete": "delete",
            }.get(str(entry.get("kind")), "edit")
            rel_stats = (
                count(entry.get("additions")),
                count(entry.get("deletions")),
                None,
            )
            store.file_op(span_id, thread_id, path, op, root, rel_stats)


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
    tool_args_hash: str | None = None,
    error_hash: str | None = None,
    exit_code: int | None = None,
    result: ResultFields | None = None,
    trace_detail: str | None = None,
) -> str | None:
    native_id = string(row["native_id"])
    thread_id = string(row["thread_id"])
    started = iso_ms(row.get(start_key))
    ended = iso_ms(row.get("completed_at"))
    observed = iso_ms(row["at"])
    if started is None:
        started = ended if ended is not None else observed
    if native_id is None or thread_id is None or started is None:
        return None
    span_id = _span_id(store, table, native_id)
    duration = ended - started if ended is not None and ended >= started else None
    store.span(
        Span(
            span_id,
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
            tool_args_hash=tool_args_hash,
            error_hash=error_hash,
            exit_code=exit_code,
            trace_detail=trace_detail,
            **(result or {}),
        )
    )
    return span_id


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


_REVIEW = re.compile(
    r"\b(?:review\w*|council|read[- ]only|prüf\w*|audit)\b", re.IGNORECASE
)
_BUILDER = re.compile(
    r"\b(?:fix(?:es|er|ing)?|beheb\w*|builder)\b|^\W*implement\w*\b", re.IGNORECASE
)
_BLOCKER_OPEN = re.compile(
    r"\bBlocker offen[*_\x60]*\s*:[ *_\x60]*(ja|nein)\b(?![/\x60])", re.IGNORECASE
)
_CLEAN_TOKENS = {
    "NO BLOCKERS",
    "NO BLOCKER",
    "KEINE BLOCKER",
    "CLEAN",
    "SHIP",
    "APPROVED",
    "APPROVE",
    "PASS",
    "FREIGABE",
}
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
_ROUND = re.compile(r"\bR([1-9]\d*)\b", re.IGNORECASE)
_NUMBERED_BLOCKER = re.compile(r"^([ \t]*)\d+[.)][ \t]+\S", re.MULTILINE)
_REVIEW_ROLES = {
    "review",
    "reviewer",
    "council",
    "review_interview",
    "code_review",
    "read_only",
    "read-only",
}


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
    rounds: Counter[str] = Counter()
    for delegate in delegates:
        title = delegate["title"] or ""
        role = (delegate["role"] or "").lower()
        if _BUILDER.search(title) or role in {
            "implement",
            "implementation",
            "implementer",
            "worker",
            "builder",
            "fixer",
        }:
            continue
        child, parent = delegate["child_thread_id"], delegate["parent_thread_id"]
        row = source.execute(
            f"""SELECT {text("text")}, created_at FROM {messages} p
                WHERE thread_id=? AND role='assistant'
                ORDER BY created_at DESC,message_id DESC LIMIT 1""",
            (child,),
        ).fetchone()
        if not row or not (body := string(row[0])):
            continue
        identified = role in _REVIEW_ROLES or bool(_REVIEW.search(title))
        verdict, score, blockers = _review_result(body, identified=identified)
        if not identified and verdict == "other":
            continue
        started = delegate["started_at_ms"] or delegate["thread_start"]
        completed = delegate["completed_at_ms"] or iso_ms(row[1])
        rounds[parent] += 1
        marker = _ROUND.search(title)
        db.execute(
            "INSERT INTO review_outcomes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                child,
                parent,
                _review_model(db, child, completed or started),
                _review_model(db, _review_implementer(db, parent, started), started),
                int(marker[1]) if marker else rounds[parent],
                verdict,
                score,
                blockers,
                started,
                completed,
            ),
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
