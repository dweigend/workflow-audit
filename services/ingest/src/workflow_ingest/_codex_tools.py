from pathlib import PurePosixPath
from shlex import join

from ._extract import (
    diff_stats_and_hash,
    is_worktree_command,
    normalize_error_hash,
    output_text,
    result_exit_code,
    result_fields,
    tool_path,
)
from ._store import Span, Store
from ._values import Record, array, digest, obj, string

_NAMES = {
    "FileChange": "apply_patch",
    "CommandExecution": "exec_command",
    "ImageView": "view_image",
}


def completed(
    store: Store,
    item: Record,
    state: Record,
    thread: str,
    at: int,
    locator: str,
) -> None:
    kind = string(item.get("type"))
    if kind not in {*_NAMES, "McpToolCall"}:
        return
    call_id = string(item.get("call_id")) or string(item.get("id")) or locator
    open_calls = obj(state.get("open_calls"))
    matched_span = string(open_calls.get(call_id))
    if matched_span and not store.has_span(matched_span):
        matched_span = None
    span_kind = "tool"
    parent = None
    span_id = digest([thread, "tool", call_id])
    if matched_span:
        span_id = matched_span
    elif kind != "ImageView":
        store.remove_legacy_codex_item(span_id, thread, locator)
        span_kind = "tool_substep"
        span_id = digest([thread, span_kind, call_id])
        if len(open_calls) == 1:
            candidate = string(next(iter(open_calls.values())))
            if candidate and store.has_span(candidate):
                parent = candidate
    name = string(item.get("tool")) if kind == "McpToolCall" else _NAMES[kind]
    result = obj(item.get("result"))
    body = _completed_output(item)
    code = result_exit_code(None, item.get("exit_code"))
    failed = (
        item.get("status") in {"failed", "error"}
        or result.get("isError") is True
        or code not in (0, None)
    )
    error = (
        normalize_error_hash(
            output_text(item.get("error")) or (output_text(item.get("stderr")) or body),
            code,
        )
        if failed
        else None
    )
    duration = obj(item.get("duration"))
    seconds, nanos = duration.get("secs"), duration.get("nanos")
    elapsed = (
        seconds * 1000 + nanos // 1_000_000
        if type(seconds) is int and type(nanos) is int and seconds >= 0 and nanos >= 0
        else None
    )
    if not matched_span:
        store.span(
            Span(
                span_id,
                thread,
                "codex",
                span_kind,
                max(0, at - (elapsed or 0)),
                locator,
                parent_id=parent,
                turn_id=string(state.get("turn")),
                tool_name=name,
                duration_ms=elapsed,
                tool_args_hash=digest(item["arguments"])
                if item.get("arguments") is not None
                else None,
            ),
            keep_first=True,
        )
        store.clear_file_ops(span_id)
    store.finish_tool(
        span_id, at, error, exit_code=code, **result_fields(body, "structured")
    )
    root = string(item.get("cwd")) or string(state.get("cwd"))
    if kind == "FileChange":
        _file_changes(store, span_id, thread, root, obj(item.get("changes")))
    elif kind == "ImageView" and (path := string(item.get("path"))):
        store.file_op(span_id, thread, path, "read", root)
    elif (
        kind == "McpToolCall"
        and name in {"Read", "read_file", "read_text_file"}
        and (path := tool_path(item.get("arguments")))
    ):
        store.file_op(span_id, thread, path, "read", root)
        _loaded_skill(store, thread, path, failed)
    elif kind == "CommandExecution":
        _command(store, item, span_id, thread, root, at, failed)


def _completed_output(item: Record) -> str | None:
    for key in ("aggregated_output", "result", "error"):
        if (body := output_text(item.get(key))) is not None:
            return body
    streams = [
        text
        for key in ("stdout", "stderr")
        if (text := output_text(item.get(key))) is not None
    ]
    return "\n".join(filter(None, streams)) if streams else None


def _file_changes(
    store: Store, span_id: str, thread: str, root: str | None, changes: Record
) -> None:
    for path, value in changes.items():
        change = obj(value)
        op = {"add": "write", "update": "edit", "delete": "delete"}.get(
            str(change.get("type"))
        )
        if op is None:
            continue
        patch = string(change.get("unified_diff"))
        content = string(change.get("content")) or ""
        stats = diff_stats_and_hash(patch) if patch else None
        if not patch and op in {"write", "delete"} and "content" in change:
            stats = diff_stats_and_hash(
                (content, "") if op == "delete" else ("", content)
            )
        store.file_op(span_id, thread, path, op, root, stats)
        if moved := string(change.get("move_path")):
            store.file_op(span_id, thread, moved, "write", root)


def _command(
    store: Store,
    item: Record,
    span_id: str,
    thread: str,
    root: str | None,
    at: int,
    failed: bool,
) -> None:
    command = item.get("command")
    args = [arg for arg in array(command) if isinstance(arg, str)]
    commands = [command] if isinstance(command, str) else [join(args), *args[1:]]
    if any(is_worktree_command(cmd) for cmd in commands):
        store.thread(thread, "codex", at, at, worktree_trigger="git_worktree_add")
    for value in array(item.get("parsed_cmd")):
        parsed = obj(value)
        if parsed.get("type") == "read" and (path := string(parsed.get("path"))):
            store.file_op(span_id, thread, path, "read", root)
            _loaded_skill(store, thread, path, failed)


def _loaded_skill(store: Store, thread: str, path: str, failed: bool) -> None:
    if not failed and PurePosixPath(path).name == "SKILL.md":
        store.provenance(thread, "codex", loaded=[PurePosixPath(path).parent.name])
