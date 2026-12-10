from dataclasses import replace
from pathlib import PurePosixPath

from ._extract import (
    classify_verify_kind,
    diff_stats_and_hash,
    output_text,
    patch_lines,
    result_exit_code,
    skill_path_name,
    tool_command,
    tool_path,
)
from ._jsonl import record_id
from ._recording import FileStats, ToolCompletion, ToolFiles, TranscriptEvent
from ._store import Store
from ._values import Record, array, count, digest, iso_ms, obj, string, strings, usage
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
    session = string(record.get("sessionId")) or key
    thread = f"{store.source_id}:{session}"
    message = obj(record.get("message"))
    event = TranscriptEvent(store, thread, _HARNESS, timestamp, f"{key}:{index}")
    included = store.includes(timestamp)
    if included and kind in {"assistant", "user", "attachment", "api-request-shape"}:
        realized = environment.get("isWorktree")
        inferred = realized is not False and root is not None and worktree_path(root)
        store.thread(
            thread,
            _HARNESS,
            timestamp,
            timestamp,
            native_session_id=string(record.get("sessionId")),
            workspace_root_hash=workspace_hash(root) if root else None,
            repo_key=repo_key(root) if root else None,
            worktree=realized
            if isinstance(realized, bool)
            else True
            if inferred
            else None,
            worktree_trigger="environment"
            if realized is True
            else "workspace_path"
            if inferred
            else None,
        )
    if kind == "assistant":
        _assistant(event, record, message, root, state)
    elif not included:
        return
    elif kind == "user":
        _user(event, record, message, key, index, state)
    elif kind == "attachment":
        _attachment(store, thread, attachment)
    elif (
        kind == "api-request-shape"
        and (system := obj(record.get("shape")).get("system")) is not None
    ):
        store.provenance(thread, _HARNESS, system=digest(system))


def _attachment(store: Store, thread: str, attachment: Record) -> None:
    kind = attachment.get("type")
    if kind == "instructions":
        files = [obj(entry) for entry in array(attachment.get("files"))]
        paths = [
            PurePosixPath(path).name
            for entry in files
            if (path := string(entry.get("path")))
        ]
        contents = [entry.get("content") for entry in files]
        store.provenance(
            thread,
            _HARNESS,
            delivered=paths,
            meta=digest(contents) if any(contents) else None,
        )
    elif kind == "skill_listing":
        names = list(filter(None, strings(attachment.get("names"))))
        store.provenance(
            thread,
            _HARNESS,
            available=names,
            meta=digest(
                attachment.get("digests") or attachment.get("content") or names
            ),
        )
    elif (
        kind == "prompt_snapshot"
        and (prompt := attachment.get("systemPrompt")) is not None
    ):
        store.provenance(thread, _HARNESS, system=digest(prompt))


def _assistant(
    event: TranscriptEvent,
    record: Record,
    message: Record,
    root: str | None,
    state: Record,
) -> None:
    store, thread, locator = event.store, event.thread_id, event.locator
    pair = [string(message.get("id")), string(record.get("requestId"))]
    span_id = digest(
        [thread, "llm", pair if any(pair) else string(record.get("uuid")) or locator]
    )
    first = span_id not in store.seen
    store.seen.add(span_id)
    if not store.includes(event.at):
        return
    if first and not store.has_span(span_id):
        store.span(
            replace(
                event.span(span_id, "llm"),
                requested_model=string(record.get("requestedModel")),
                executed_model=string(message.get("model")),
                tokens=usage(obj(message.get("usage")), _TOKENS),
            ),
            keep_first=True,
        )
    for position, item in enumerate(array(message.get("content"))):
        tool = obj(item)
        if tool.get("type") != "tool_use":
            continue
        call_id = string(tool.get("id")) or f"{locator}:{position}"
        tool_id = digest([thread, "tool", call_id])
        name, args = string(tool.get("name")), tool.get("input")
        store.span(
            replace(
                event.span(tool_id, "tool"),
                parent_id=span_id if store.has_span(span_id) else None,
                tool_name=name,
                tool_args_hash=digest(args) if "input" in tool else None,
                verify_kind=classify_verify_kind(name, tool_command(name, args)),
            ),
            keep_first=True,
        )
        _tool_input(event.files(tool_id, root), tool, state, event.at)


def _tool_input(files: ToolFiles, tool: Record, state: Record, at: int) -> None:
    args = obj(tool.get("input"))
    name = tool.get("name")
    path = tool_path(args)
    skill = None
    if name == "Read" and path:
        files.record(path, "read")
        skill = skill_path_name(path)
    elif name in ("Edit", "Write") and path:
        old, new = (
            (args.get("old_string"), args.get("new_string"))
            if name == "Edit"
            else ("", args.get("content"))
        )
        stats = (
            diff_stats_and_hash((old, new))
            if isinstance(old, str) and isinstance(new, str)
            else None
        )
        obj(state.setdefault("pending_writes", {}))[files.span_id] = (
            path,
            "edit" if name == "Edit" else "write",
            files.root,
            stats,
        )
    elif name == "Skill":
        skill = string(args.get("skill"))
    elif name == "Bash" and (command := string(args.get("command"))):
        files.command(command, _HARNESS, at)
    if skill:
        obj(state.setdefault("skills", {}))[files.span_id] = PurePosixPath(skill).name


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
    code = result_exit_code(
        detail if failed else None, meta.get("exitCode", meta.get("exit_code"))
    )
    ToolCompletion(
        body,
        code,
        failed,
        detail,
        representation="truncated" if meta.get("persistedOutputPath") else "transcript",
    ).finish(store, span_id, at)
    skill = string(obj(state.get("skills")).pop(span_id, None))
    pending = obj(state.get("pending_writes")).pop(span_id, None)
    if failed:
        for op in ("edit", "write"):
            store.clear_file_ops(span_id, op)
        return
    if meta.get("success") is True or body is not None:
        skill = skill or (
            string(meta.get("commandName")) if meta.get("success") is True else None
        )
        if skill:
            store.provenance(
                files.thread_id, _HARNESS, loaded=[PurePosixPath(skill).name]
            )
    if not store.has_span(span_id):
        return
    path = string(meta.get("filePath"))
    patch = patch_lines(meta.get("structuredPatch"))
    if path and patch:
        files.patch(path, "edit" if "oldString" in meta else "write", patch)
    elif isinstance(pending, (list, tuple)) and len(pending) == 4:
        # A resumed cursor has JSON lists for both the write and its stats.
        path, op, root, stats = pending
        queued = ToolFiles(
            store, span_id, files.thread_id, root if isinstance(root, str) else None
        )
        queued.record(str(path), str(op), _pending_stats(stats))
    _bash_edits(files, obj(meta.get("bashEditDiff")))


def _pending_stats(value: object) -> FileStats | None:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        added, deleted, hunk = value
        return count(added), count(deleted), string(hunk)
    return None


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
    event: TranscriptEvent,
    record: Record,
    message: Record,
    key: str,
    index: int,
    state: Record,
) -> None:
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
            else record_id(store, key, index, "user")
        )
        store.span(event.span(span_id, "user"), keep_first=True)
