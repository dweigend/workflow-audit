from . import _values as v
from ._codex_tools import completed
from ._extract import command_text, is_verify_command, output_text, result_exit_code
from ._jsonl import record_id
from ._recording import ToolCompletion, TranscriptEvent
from ._store import Store
from ._values import Record
from ._workspace import repo_key, workspace_hash, worktree_path

_CALLS = ("custom_tool_call", "function_call")
_OUTPUTS = ("custom_tool_call_output", "function_call_output")
_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cached_input_tokens",
    "cacheWriteTokens": "cache_write_input_tokens",
    "reasoningTokens": "reasoning_output_tokens",
}


def collect(store: Store, record: Record, state: Record, key: str, index: int) -> None:
    payload = v.obj(record.get("payload"))
    kind = record.get("type")
    timestamp = v.iso_ms(record.get("timestamp"))
    if kind == "session_meta":
        state["session"] = v.string(payload.get("id")) or v.string(
            payload.get("session_id")
        )
        state["started"] = v.iso_ms(payload.get("timestamp")) or timestamp
        state["root"] = state["cwd"] = v.string(payload.get("cwd")) or next(
            iter(v.strings(payload.get("runtime_workspace_roots"))), None
        )
    elif kind == "turn_context":
        if cwd := v.string(payload.get("cwd")):
            state["cwd"] = cwd
        state["model"] = v.string(payload.get("model"))
        state["turn"] = v.string(payload.get("turn_id")) or v.string(
            payload.get("root_turn_id")
        )
    if timestamp is None:
        return
    thread = f"{store.source_id}:{v.string(state.get('session')) or key}"
    locator = f"{key}:{index}"
    if kind == "response_item":
        _track_call(payload, state, thread, locator)
    elif kind == "event_msg" and payload.get("type") == "task_complete":
        state.pop("open_calls", None)
        state.pop("structured_results", None)
    if not store.includes(timestamp):
        return
    if not state.get("emitted") or kind in {"session_meta", "turn_context"}:
        cwd = v.string(state.get("cwd"))
        worktree = bool(cwd and worktree_path(cwd))
        root = v.string(state.get("root")) or cwd
        store.thread(
            thread,
            "codex",
            v.count(state.get("started")) or timestamp,
            timestamp,
            native_session_id=v.string(state.get("session")),
            workspace_root_hash=workspace_hash(root) if root else None,
            repo_key=repo_key(root) if root else None,
            worktree=worktree or None,
            worktree_trigger="workspace_path" if worktree else None,
        )
    state["emitted"] = True
    event = TranscriptEvent(store, thread, "codex", timestamp, locator)
    if kind == "event_msg":
        _event(event, payload, state, key, index)
    elif kind == "response_item":
        _response(event, payload, state)
    elif kind == "compacted":
        store.span(event.span(record_id(store, key, index, "compaction"), "compaction"))


def _event(
    event: TranscriptEvent, payload: Record, state: Record, key: str, index: int
) -> None:
    store = event.store
    event_type = payload.get("type")
    if event_type == "item_completed":
        completed(event, v.obj(payload.get("item")), state)
    elif event_type == "token_count":
        tokens = v.usage(
            v.obj(v.obj(payload.get("info")).get("last_token_usage")), _TOKENS
        )
        if tokens:
            span = event.span(record_id(store, key, index, "usage"), "llm")
            span.tokens = tokens
            span.requested_model = v.string(state.get("model"))
            span.executed_model = v.string(payload.get("model"))
            store.span(span)
    elif event_type == "task_complete":
        turn = v.string(payload.get("turn_id")) or v.string(state.get("turn"))
        duration = v.count(payload.get("duration_ms"))
        span_id = v.digest([event.thread_id, "turn", turn or event.locator])
        span = event.span(span_id, "turn")
        span.started_at_ms = max(0, event.at - (duration or 0))
        span.duration_ms = duration
        store.span(span)


def _track_call(payload: Record, state: Record, thread: str, locator: str) -> None:
    kind = payload.get("type")
    call_id = _call_id(payload)
    if kind in _CALLS:
        key = call_id or locator
        open_calls = v.obj(state.get("open_calls"))
        open_calls[key] = v.digest([thread, "tool", key])
        state["open_calls"] = open_calls
    elif kind in _OUTPUTS and call_id:
        v.obj(state.get("open_calls")).pop(call_id, None)


def _call_id(payload: Record) -> str | None:
    return v.string(payload.get("call_id")) or v.string(payload.get("id"))


def _response(event: TranscriptEvent, payload: Record, state: Record) -> None:
    store, thread, locator = event.store, event.thread_id, event.locator
    kind = payload.get("type")
    call_id = _call_id(payload)
    span_id = v.digest([thread, "tool", call_id or locator])
    if kind in _CALLS:
        args = payload.get("arguments", payload.get("input"))
        name = v.string(payload.get("name"))
        shell = name in {"exec_command", "shell", "shell_command"}
        command = (
            command_text(v.read_object(args) if isinstance(args, str) else args)
            if shell
            else None
        )
        span = event.span(span_id, "tool")
        span.tool_name = name
        span.is_verify = is_verify_command(command)
        span.tool_args_hash = v.digest(args) if args is not None else None
        store.span(span, keep_first=True)
        store.clear_file_ops(span_id)
        if name == "apply_patch":
            store.text(thread, span_id, event.at, "tool", "diff", output_text(args))
    elif kind in _OUTPUTS and call_id:
        body = output_text(payload.get("output"))
        store.text(
            thread, span_id, event.at, "tool", "result", body, record_key=locator
        )
        row = store.db.execute(
            "SELECT exit_code FROM spans WHERE span_id=?", (span_id,)
        ).fetchone()
        structured = v.obj(state.get("structured_results")).pop(span_id, None)
        if row and not structured and row["exit_code"] is None:
            code = result_exit_code(body)
            failed = payload.get("status") == "failed" or code not in (0, None)
            ToolCompletion(body, code, failed, body).finish(store, span_id, event.at)
    elif kind == "message" and payload.get("role") in ("user", "assistant"):
        role = "user" if payload["role"] == "user" else "assistant"
        span_id = v.digest([thread, role, v.string(payload.get("id")) or locator])
        store.text(
            thread, span_id, event.at, role, "text", output_text(payload.get("content"))
        )
        store.span(
            event.span(span_id, "user" if role == "user" else "assistant_message"),
            keep_first=True,
        )
