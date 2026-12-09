from pathlib import PurePosixPath

from ._extract import (
    command_reads,
    diff_stats_and_hash,
    is_worktree_command,
    normalize_error_hash,
    output_text,
    patch_lines,
    result_exit_code,
    result_fields,
    tool_path,
)
from ._jsonl import record_id
from ._store import Span, Store
from ._values import Record, array, digest, iso_ms, obj, string, usage
from ._workspace import workspace_hash, worktree_path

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
    locator = f"{key}:{index}"
    if not store.includes(timestamp):
        if kind == "assistant":
            _assistant(store, record, message, thread, timestamp, locator, root, state)
        return
    if kind in {"assistant", "user", "attachment", "api-request-shape"}:
        realized = environment.get("isWorktree")
        inferred = realized is not False and root is not None and worktree_path(root)
        store.thread(
            thread,
            _HARNESS,
            timestamp,
            timestamp,
            native_session_id=string(record.get("sessionId")),
            workspace_root_hash=workspace_hash(root) if root else None,
            worktree=True
            if realized is True or inferred
            else (False if realized is False else None),
            worktree_trigger="environment"
            if realized is True
            else "workspace_path"
            if inferred
            else None,
        )
    if kind == "assistant":
        _assistant(store, record, message, thread, timestamp, locator, root, state)
    elif kind == "user":
        _user(store, record, message, thread, timestamp, key, index, state)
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
        paths = [
            PurePosixPath(path).name
            for entry in array(attachment.get("files"))
            if (path := string(obj(entry).get("path")))
        ]
        contents = [
            obj(entry).get("content") for entry in array(attachment.get("files"))
        ]
        store.provenance(
            thread,
            _HARNESS,
            delivered=paths,
            meta=digest(contents) if any(contents) else None,
        )
    elif kind == "skill_listing":
        names = [
            name for value in array(attachment.get("names")) if (name := string(value))
        ]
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
    store: Store,
    record: Record,
    message: Record,
    thread: str,
    timestamp: int,
    locator: str,
    root: str | None,
    state: Record,
) -> None:
    pair = [string(message.get("id")), string(record.get("requestId"))]
    span_id = digest(
        [thread, "llm", pair if any(pair) else string(record.get("uuid")) or locator]
    )
    first = span_id not in store.seen
    store.seen.add(span_id)
    if not store.includes(timestamp):
        return
    if first and not store.has_span(span_id):
        store.span(
            Span(
                span_id,
                thread,
                "claude_code",
                "llm",
                timestamp,
                locator,
                requested_model=string(record.get("requestedModel")),
                executed_model=string(message.get("model")),
                tokens=usage(obj(message.get("usage")), _TOKENS),
            ),
            keep_first=True,
        )
    for position, item in enumerate(array(message.get("content"))):
        tool = obj(item)
        if tool.get("type") == "tool_use":
            call_id = string(tool.get("id")) or f"{locator}:{position}"
            tool_id = digest([thread, "tool", call_id])
            store.span(
                Span(
                    tool_id,
                    thread,
                    "claude_code",
                    "tool",
                    timestamp,
                    locator,
                    parent_id=span_id if store.has_span(span_id) else None,
                    tool_name=string(tool.get("name")),
                    tool_args_hash=digest(tool["input"]) if "input" in tool else None,
                ),
                keep_first=True,
            )

            _tool_input(store, thread, tool_id, tool, root, state, timestamp)


def _tool_input(
    store: Store,
    thread: str,
    span_id: str,
    tool: Record,
    root: str | None,
    state: Record,
    at: int,
) -> None:
    args = obj(tool.get("input"))
    name = tool.get("name")
    path = tool_path(args)
    if path and name in {"Read", "Write", "Edit"}:
        stats = None
        if (
            name == "Edit"
            and isinstance(args.get("old_string"), str)
            and isinstance(args.get("new_string"), str)
        ):
            stats = diff_stats_and_hash(
                (str(args["old_string"]), str(args["new_string"]))
            )
        elif name == "Write" and isinstance(args.get("content"), str):
            stats = diff_stats_and_hash(("", str(args["content"])))
        if name == "Read":
            store.file_op(span_id, thread, path, "read", root, stats)
        else:
            pending_writes = obj(state.setdefault("pending_writes", {}))
            pending_writes[span_id] = (
                path,
                "edit" if name == "Edit" else "write",
                root,
                stats,
            )
    skill = (
        string(args.get("skill"))
        if name == "Skill"
        else (
            PurePosixPath(path).parent.name
            if name == "Read" and path and PurePosixPath(path).name == "SKILL.md"
            else None
        )
    )
    if skill:
        pending = obj(state.setdefault("skills", {}))
        pending[span_id] = PurePosixPath(skill).name
    if name == "Bash" and (command := string(args.get("command"))):
        store.clear_file_ops(span_id, "read")
        for read in command_reads(command):
            store.file_op(span_id, thread, read, "read", root)
        if is_worktree_command(command):
            store.thread(thread, _HARNESS, at, at, worktree_trigger="git_worktree_add")


def _tool_result(
    store: Store,
    thread: str,
    span_id: str,
    result: Record,
    extra: object,
    root: str | None,
    state: Record,
    at: int,
) -> None:
    meta = obj(extra)
    body = output_text(result.get("content"))
    if body is None:
        body = output_text(extra)
        if body is None and (stdout := output_text(meta.get("stdout"))) is not None:
            body = stdout
    failed = result.get("is_error") is True
    detail = body or output_text(meta.get("stderr")) or output_text(extra)
    code = result_exit_code(
        detail if failed else None, meta.get("exitCode", meta.get("exit_code"))
    )
    store.finish_tool(
        span_id,
        at,
        normalize_error_hash(detail, code) if failed else None,
        exit_code=code,
        **result_fields(
            body, "truncated" if meta.get("persistedOutputPath") else "transcript"
        ),
    )
    skill = string(obj(state.get("skills")).pop(span_id, None))
    if not failed and (meta.get("success") is True or body is not None):
        skill = skill or (
            string(meta.get("commandName")) if meta.get("success") is True else None
        )
        if skill:
            store.provenance(thread, _HARNESS, loaded=[PurePosixPath(skill).name])
    pending_write = obj(state.get("pending_writes")).pop(span_id, None)
    if failed:
        store.clear_file_ops(span_id, "edit")
        store.clear_file_ops(span_id, "write")
    path = string(meta.get("filePath"))
    patch = patch_lines(meta.get("structuredPatch"))
    if path and patch and not failed and store.has_span(span_id):
        op = "edit" if "oldString" in meta else "write"
        store.file_op(span_id, thread, path, op, root, diff_stats_and_hash(patch))
    elif (
        not failed
        and isinstance(pending_write, (list, tuple))
        and len(pending_write) == 4
        and store.has_span(span_id)
    ):
        w_path, w_op, w_root, w_stats = pending_write
        stats_tuple = (
            tuple(w_stats)
            if isinstance(w_stats, (list, tuple)) and len(w_stats) == 3
            else None
        )
        store.file_op(
            span_id,
            thread,
            str(w_path),
            str(w_op),
            w_root if isinstance(w_root, str) else None,
            stats_tuple,
        )
    if not failed and store.has_span(span_id):
        _bash_edits(store, thread, span_id, obj(meta.get("bashEditDiff")), root)


def _bash_edits(
    store: Store, thread: str, span_id: str, diff: Record, root: str | None
) -> None:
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
            op = "delete" if entry.get("deleted") is True else changes.pop(path, "edit")
            changes.pop(path, None)
            patch = patch_lines(entry.get("hunks"))
            store.file_op(
                span_id,
                thread,
                path,
                op,
                root,
                diff_stats_and_hash(patch) if patch else None,
            )
    for path, op in changes.items():
        store.file_op(span_id, thread, path, op, root)


def _user(
    store: Store,
    record: Record,
    message: Record,
    thread: str,
    timestamp: int,
    key: str,
    index: int,
    state: Record,
) -> None:
    content = array(message.get("content"))
    results = [obj(item) for item in content if obj(item).get("type") == "tool_result"]
    for result in results:
        call_id = string(result.get("tool_use_id"))
        if call_id:
            _tool_result(
                store,
                thread,
                digest([thread, "tool", call_id]),
                result,
                record.get("toolUseResult") if len(results) == 1 else None,
                string(state.get("cwd")),
                state,
                timestamp,
            )
    if not results or len(results) != len(content):
        native_id = string(record.get("uuid"))
        span_id = (
            digest([thread, "user", native_id])
            if native_id
            else record_id(store, key, index, "user")
        )
        store.span(
            Span(span_id, thread, "claude_code", "user", timestamp, f"{key}:{index}"),
            keep_first=True,
        )
