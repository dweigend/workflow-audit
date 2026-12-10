import re
from dataclasses import replace

from ._codex_tools import completed
from ._extract import classify_verify_kind, output_text, result_exit_code, tool_command
from ._jsonl import record_id
from ._recording import ToolCompletion, TranscriptEvent
from ._store import Store
from ._values import (
    Record,
    array,
    count,
    digest,
    iso_ms,
    obj,
    read_object,
    string,
    strings,
    usage,
)
from ._workspace import repo_key, workspace_hash, worktree_path

_INSTRUCTION_HEADER = re.compile(r"(?m)^(?:#{1,6}\s+)?([\w.-]+\.md) instructions\b")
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
    payload = obj(record.get("payload"))
    kind = record.get("type")
    timestamp = iso_ms(record.get("timestamp"))
    if kind == "session_meta":
        state["session"] = string(payload.get("id")) or string(
            payload.get("session_id")
        )
        state["started"] = iso_ms(payload.get("timestamp")) or timestamp
        if (base := obj(payload.get("base_instructions")).get("text")) is not None:
            state["system"] = digest(base)
        state["root"] = state["cwd"] = string(payload.get("cwd")) or next(
            iter(strings(payload.get("runtime_workspace_roots"))), None
        )
    elif kind == "turn_context":
        if cwd := string(payload.get("cwd")):
            state["cwd"] = cwd
        state["model"] = string(payload.get("model"))
        state["turn"] = string(payload.get("turn_id")) or string(
            payload.get("root_turn_id")
        )
    changed = _provenance_state(payload, kind, state)
    if timestamp is None:
        return
    thread = f"{store.source_id}:{string(state.get('session')) or key}"
    locator = f"{key}:{index}"
    if kind == "response_item":
        _track_call(payload, state, thread, locator)
    elif kind == "event_msg" and payload.get("type") == "task_complete":
        state.pop("open_calls", None)
    if not store.includes(timestamp):
        return
    if not state.get("emitted") or kind in {"session_meta", "turn_context"}:
        cwd = string(state.get("cwd"))
        worktree = bool(cwd and worktree_path(cwd))
        root = string(state.get("root")) or cwd
        store.thread(
            thread,
            "codex",
            count(state.get("started")) or timestamp,
            timestamp,
            native_session_id=string(state.get("session")),
            workspace_root_hash=workspace_hash(root) if root else None,
            repo_key=repo_key(root) if root else None,
            worktree=True if worktree else None,
            worktree_trigger="workspace_path" if worktree else None,
        )
    if changed or not state.get("emitted") or kind == "session_meta":
        _emit_provenance(store, thread, state)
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
        completed(event, obj(payload.get("item")), state)
    elif event_type == "token_count":
        tokens = usage(obj(obj(payload.get("info")).get("last_token_usage")), _TOKENS)
        if tokens:
            store.span(
                replace(
                    event.span(record_id(store, key, index, "usage"), "llm"),
                    turn_id=string(state.get("turn")),
                    requested_model=string(state.get("model")),
                    executed_model=string(payload.get("model")),
                    tokens=tokens,
                )
            )
    elif event_type == "task_complete":
        turn = string(payload.get("turn_id")) or string(state.get("turn"))
        duration = count(payload.get("duration_ms"))
        span_id = digest([event.thread_id, "turn", turn or event.locator])
        store.span(
            replace(
                event.span(span_id, "turn"),
                started_ms=max(0, event.at - duration)
                if duration is not None
                else event.at,
                turn_id=turn,
                duration_ms=duration,
            )
        )


def _track_call(payload: Record, state: Record, thread: str, locator: str) -> None:
    kind = payload.get("type")
    call_id = _call_id(payload)
    if kind in _CALLS:
        key = call_id or locator
        open_calls = obj(state.get("open_calls"))
        open_calls[key] = digest([thread, "tool", key])
        state["open_calls"] = open_calls
    elif kind in _OUTPUTS and call_id:
        obj(state.get("open_calls")).pop(call_id, None)


def _call_id(payload: Record) -> str | None:
    return string(payload.get("call_id")) or string(payload.get("id"))


def _response(event: TranscriptEvent, payload: Record, state: Record) -> None:
    store, thread, locator = event.store, event.thread_id, event.locator
    kind = payload.get("type")
    call_id = _call_id(payload)
    span_id = digest([thread, "tool", call_id or locator])
    turn = string(state.get("turn"))
    if kind in _CALLS:
        args = payload.get("arguments", payload.get("input"))
        name = string(payload.get("name"))
        parsed = read_object(args) if isinstance(args, str) else args
        store.span(
            replace(
                event.span(span_id, "tool"),
                turn_id=turn,
                tool_name=name,
                tool_args_hash=digest(args) if args is not None else None,
                verify_kind=classify_verify_kind(name, tool_command(name, parsed)),
            ),
            keep_first=True,
        )
        store.clear_file_ops(span_id)
    elif kind in _OUTPUTS and call_id:
        row = store.db.execute(
            "SELECT result_repr, exit_code FROM spans WHERE span_id=?", (span_id,)
        ).fetchone()
        if row and row["result_repr"] != "structured" and row["exit_code"] is None:
            body = output_text(payload.get("output"))
            code = result_exit_code(body)
            failed = payload.get("status") == "failed" or code not in (0, None)
            ToolCompletion(body, code, failed, body).finish(store, span_id, event.at)
    elif kind == "message" and payload.get("role") in ("user", "assistant"):
        role = str(payload["role"])
        span_id = digest([thread, role, string(payload.get("id")) or locator])
        store.span(
            replace(
                event.span(span_id, "user" if role == "user" else "assistant_message"),
                turn_id=turn,
            ),
            keep_first=True,
        )


def _provenance_state(payload: Record, kind: object, state: Record) -> bool:
    if kind == "world_state":
        world = obj(payload.get("state"))
        agents = obj(world.get("agents_md"))
        skills = obj(world.get("host_skills"))
        if string(agents.get("text")):
            state["delivered"] = sorted(
                set(strings(state.get("delivered"))) | {"AGENTS.md"}
            )
            state["meta"] = digest(agents["text"])
        if body := string(skills.get("body")):
            state["catalog"] = sorted(
                set(re.findall(r"(?m)^\s*- ([\w.:-]+):[^\n]*SKILL\.md", body))
            )
            state.setdefault("meta", digest(body))
        return bool(agents or skills)
    if (
        kind == "response_item"
        and payload.get("type") == "message"
        and payload.get("role") == "developer"
    ) and (text := output_text(payload.get("content"))):
        state["meta"] = digest(text)
        state["delivered"] = sorted(
            set(strings(state.get("delivered")))
            | set(_INSTRUCTION_HEADER.findall(text))
        )
        return True
    return False


def _emit_provenance(store: Store, thread: str, state: Record) -> None:
    if any(
        key in state for key in ("meta", "system", "catalog", "delivered")
    ) or store.instructions.get("codex"):
        store.provenance(
            thread,
            "codex",
            system=string(state.get("system")),
            meta=string(state.get("meta")),
            available=array(state.get("catalog")) if "catalog" in state else None,
            delivered=strings(state.get("delivered")) if "delivered" in state else None,
        )
