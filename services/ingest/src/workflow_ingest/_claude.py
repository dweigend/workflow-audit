from difflib import unified_diff

from ._extract import (
    diff_stats_and_hash,
    is_verify_command,
    output_text,
    patch_lines,
    result_exit_code,
    tool_path,
)
from ._recording import ToolCompletion, ToolFiles, TranscriptEvent, file_stats
from ._store import Store
from ._values import Record, array, digest, iso_ms, obj, string, usage
from ._workspace import repo_key, workspace_hash, worktree_path

_HARNESS = "claude_code"
_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_input_tokens",
    "cacheWriteTokens": "cache_creation_input_tokens",
}


def collect(store: Store, record: Record, state: Record, key: str, index: int) -> None:
    kind = record.get("type")
    timestamp = iso_ms(record.get("timestamp"))
    if timestamp is None:
        return
    attachment = obj(record.get("attachment"))
    environment = (
        obj(attachment.get("snapshot"))
        if attachment.get("type") == "environment"
        else {}
    )
    cwd = string(environment.get("workingDirectory")) or string(record.get("cwd"))
    if cwd:
        state["cwd"] = cwd
    root = string(state.get("cwd"))
    session = string(record.get("sessionId"))
    thread = f"{store.source_id}:{session or key}"
    message = obj(record.get("message"))
    event = TranscriptEvent(store, thread, _HARNESS, timestamp, f"{key}:{index}")
    included = store.includes(timestamp)
    if included and kind in {"assistant", "user", "attachment"}:
        realized = environment.get("isWorktree")
        inferred = realized is not False and root is not None and worktree_path(root)
        worktree = realized if isinstance(realized, bool) else inferred or None
        trigger = "workspace_path" if inferred else None
        if realized is True:
            trigger = "environment"
        store.thread(
            thread,
            _HARNESS,
            timestamp,
            timestamp,
            native_session_id=session,
            workspace_root_hash=workspace_hash(root) if root else None,
            repo_key=repo_key(root) if root else None,
            worktree=worktree,
            worktree_trigger=trigger,
        )
    if kind == "assistant":
        _assistant(event, record, message, root, state)
    elif included and kind == "user":
        _user(event, record, key, index, state)


def _assistant(
    event: TranscriptEvent,
    record: Record,
    message: Record,
    root: str | None,
    state: Record,
) -> None:
    store, thread, locator = event.store, event.thread_id, event.locator
    pair = [string(message.get("id")), string(record.get("requestId"))]
    turn = pair if any(pair) else string(record.get("uuid")) or locator
    span_id = digest([thread, "llm", turn])
    first = span_id not in store.seen
    store.seen.add(span_id)
    if not store.includes(event.at):
        return
    parent = store.has_span(span_id)
    if first and not parent:
        tokens = usage(obj(message.get("usage")), _TOKENS)
        if "inputTokens" in tokens:
            tokens["inputIncludesCache"] = False
        span = event.span(span_id, "llm")
        span.tokens = tokens
        span.requested_model = string(record.get("requestedModel"))
        span.executed_model = string(message.get("model"))
        store.span(span, keep_first=True)
        parent = True
    for position, item in enumerate(array(message.get("content"))):
        tool = obj(item)
        if tool.get("type") == "text":
            store.text(
                thread,
                span_id,
                event.at,
                "assistant",
                "text",
                string(tool.get("text")),
                record_key=(locator, position),
            )
        if tool.get("type") != "tool_use":
            continue
        call_id = string(tool.get("id")) or f"{locator}:{position}"
        tool_id = digest([thread, "tool", call_id])
        name, args = string(tool.get("name")), tool.get("input")
        verify = name == "Bash" and is_verify_command(string(obj(args).get("command")))
        span = event.span(tool_id, "tool")
        span.parent_span_id = span_id if parent else None
        span.tool_name = name
        span.is_verify = verify
        span.tool_args_hash = digest(args) if "input" in tool else None
        store.span(span, keep_first=True)
        _tool_input(event.files(tool_id, root), tool, state, event.at)


def _tool_input(files: ToolFiles, tool: Record, state: Record, at: int) -> None:
    args = obj(tool.get("input"))
    name = tool.get("name")
    path = tool_path(args)
    if name == "Read" and path:
        files.record(path, "read")
    elif name in ("Edit", "Write") and path:
        old = args.get("old_string") if name == "Edit" else ""
        new = args.get("new_string" if name == "Edit" else "content")
        store, span_id = files.store, files.span_id
        stats = None
        if isinstance(old, str) and isinstance(new, str):
            stats = diff_stats_and_hash((old, new))
            if store.text_sink is not None:
                diff = unified_diff(old.splitlines(), new.splitlines(), lineterm="")
                store.text(
                    files.thread_id, span_id, at, "tool", "diff", "\n".join(diff)
                )
        obj(state.setdefault("pending_writes", {}))[files.span_id] = (
            path,
            "edit" if name == "Edit" else "write",
            files.root,
            stats,
        )
    elif name == "Bash" and (command := string(args.get("command"))):
        files.command(command, _HARNESS, at)


def _tool_result(
    files: ToolFiles, result: Record, extra: object, state: Record, at: int
) -> None:
    store, span_id = files.store, files.span_id
    meta = obj(extra)
    body = output_text(result.get("content"))
    if body is None:
        body = output_text(extra)
    if body is None:
        body = output_text(meta.get("stdout"))
    failed = result.get("is_error") is True
    detail = body or output_text(meta.get("stderr")) or output_text(extra)
    store.text(files.thread_id, span_id, at, "tool", "result", detail)
    code = result_exit_code(
        detail if failed else None, meta.get("exitCode", meta.get("exit_code"))
    )
    ToolCompletion(body, code, failed, detail).finish(store, span_id, at)
    pending = obj(state.get("pending_writes")).pop(span_id, None)
    if failed:
        for op in ("edit", "write"):
            store.clear_file_ops(span_id, op)
        return
    if not store.has_span(span_id):
        return
    path = string(meta.get("filePath"))
    patch = patch_lines(meta.get("structuredPatch"))
    store.text(files.thread_id, span_id, at, "tool", "diff", patch)
    if path and patch:
        files.patch(path, "edit" if "oldString" in meta else "write", patch)
    elif isinstance(pending, (list, tuple)) and len(pending) == 4:
        # A resumed cursor has JSON lists for both the write and its stats.
        path, op, root, stats = pending
        root = root if isinstance(root, str) else None
        store.file_op(
            span_id, files.thread_id, str(path), str(op), root, file_stats(stats)
        )
    _bash_edits(files, obj(meta.get("bashEditDiff")))


def _bash_edits(files: ToolFiles, diff: Record) -> None:
    changes = {
        path: op
        for key, op in (
            ("changedFiles", "edit"),
            ("createdFiles", "write"),
            ("deletedFiles", "delete"),
        )
        for path in array(diff.get(key))
        if isinstance(path, str)
    }
    for value in array(diff.get("files")):
        entry = obj(value)
        if path := string(entry.get("filePath")):
            op = changes.pop(path, "edit")
            if entry.get("deleted") is True:
                op = "delete"
            files.patch(path, op, patch_lines(entry.get("hunks")))
    for path, op in changes.items():
        files.record(path, op)


def _user(
    event: TranscriptEvent, record: Record, key: str, index: int, state: Record
) -> None:
    message = obj(record.get("message"))
    store, thread = event.store, event.thread_id
    content = array(message.get("content"))
    results = [
        item for value in content if (item := obj(value)).get("type") == "tool_result"
    ]
    extra = record.get("toolUseResult") if len(results) == 1 else None
    for result in results:
        if call_id := string(result.get("tool_use_id")):
            span_id = digest([thread, "tool", call_id])
            files = event.files(span_id, string(state.get("cwd")))
            _tool_result(files, result, extra, state, event.at)
    if not results or len(results) != len(content):
        native_id = string(record.get("uuid"))
        span_id = (
            digest([thread, "user", native_id])
            if native_id
            else digest([store.source_id, key, index, "user"])
        )
        store.span(event.span(span_id, "user"), keep_first=True)
        body = message.get("content")
        if isinstance(body, list):
            body = [item for item in body if obj(item).get("type") == "text"]
        store.text(thread, span_id, event.at, "user", "text", output_text(body))
