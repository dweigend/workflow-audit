from dataclasses import replace
from shlex import join

from ._extract import (
    is_verify_command,
    is_worktree_command,
    output_text,
    result_exit_code,
    tool_path,
)
from ._recording import ToolCompletion, ToolFiles, TranscriptEvent
from ._values import Record, array, digest, obj, string, strings

_NAMES = {
    "FileChange": "apply_patch",
    "CommandExecution": "exec_command",
    "ImageView": "view_image",
}


def completed(event: TranscriptEvent, item: Record, state: Record) -> None:
    kind = string(item.get("type"))
    if kind not in {*_NAMES, "McpToolCall"}:
        return
    call_id = string(item.get("call_id")) or string(item.get("id")) or event.locator
    name = string(item.get("tool")) if kind == "McpToolCall" else _NAMES[kind]
    span_id = _completion_span(event, item, state, call_id, kind, name)
    result = obj(item.get("result"))
    body = _completed_output(item)
    code = result_exit_code(None, item.get("exit_code"))
    failed = (
        item.get("status") in {"failed", "error"}
        or result.get("isError") is True
        or code not in (0, None)
    )
    detail = output_text(item.get("error")) or output_text(item.get("stderr")) or body
    ToolCompletion(body, code, failed, detail).finish(event.store, span_id, event.at)
    if span_id in obj(state.get("open_calls")).values():
        obj(state.setdefault("structured_results", {}))[span_id] = True
    files = event.files(span_id, string(item.get("cwd")) or string(state.get("cwd")))
    if kind == "FileChange":
        _file_changes(files, obj(item.get("changes")))
    elif kind == "ImageView" and (path := string(item.get("path"))):
        files.record(path, "read")
    elif kind == "McpToolCall" and name in {"Read", "read_file", "read_text_file"}:
        if path := tool_path(item.get("arguments")):
            files.record(path, "read")
    elif kind == "CommandExecution":
        _command(files, item, event.at)


def _completion_span(
    event: TranscriptEvent,
    item: Record,
    state: Record,
    call_id: str,
    kind: str,
    name: str | None,
) -> str:
    store, thread = event.store, event.thread_id
    args = item.get("arguments")
    open_calls = obj(state.get("open_calls"))
    if (matched := string(open_calls.get(call_id))) and store.has_span(matched):
        return matched
    span_kind = "tool" if kind == "ImageView" else "tool_substep"
    parent = None
    if span_kind == "tool_substep" and len(open_calls) == 1:
        candidate = string(next(iter(open_calls.values())))
        if candidate and store.has_span(candidate):
            parent = candidate
    span_id = digest([thread, span_kind, call_id])
    duration = obj(item.get("duration"))
    seconds, nanos = duration.get("secs"), duration.get("nanos")
    elapsed = (
        seconds * 1000 + nanos // 1_000_000
        if type(seconds) is int and type(nanos) is int and seconds >= 0 and nanos >= 0
        else None
    )
    store.span(
        replace(
            event.span(span_id, span_kind),
            started_ms=max(0, event.at - (elapsed or 0)),
            parent_id=parent,
            tool_name=name,
            duration_ms=elapsed,
            tool_args_hash=digest(args) if args is not None else None,
        ),
        keep_first=True,
    )
    store.clear_file_ops(span_id)
    return span_id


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


def _file_changes(files: ToolFiles, changes: Record) -> None:
    for path, value in changes.items():
        change = obj(value)
        op = {"add": "write", "update": "edit", "delete": "delete"}.get(
            str(change.get("type"))
        )
        if op is None:
            continue
        patch: str | tuple[str, str] | None = string(change.get("unified_diff"))
        if not patch and op in {"write", "delete"} and "content" in change:
            content = string(change.get("content")) or ""
            patch = (content, "") if op == "delete" else ("", content)
        files.patch(path, op, patch)
        if moved := string(change.get("move_path")):
            files.record(moved, "write")


def _command(files: ToolFiles, item: Record, at: int) -> None:
    command = item.get("command")
    args = strings(command)
    commands = [command] if isinstance(command, str) else [join(args), *args[1:]]
    if is_verify_command(commands[0]):
        files.store.db.execute(
            "UPDATE spans SET is_verify=1 WHERE span_id=?", (files.span_id,)
        )
    if any(is_worktree_command(cmd) for cmd in commands):
        files.store.thread(
            files.thread_id, "codex", at, at, worktree_trigger="git_worktree_add"
        )
    for value in array(item.get("parsed_cmd")):
        parsed = obj(value)
        if parsed.get("type") == "read" and (path := string(parsed.get("path"))):
            files.record(path, "read")
