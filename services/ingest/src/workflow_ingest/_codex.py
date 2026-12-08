import re

from ._codex_tools import completed
from ._extract import normalize_error_hash, output_text, result_exit_code, result_fields
from ._jsonl import record_id
from ._store import Span, Store
from ._values import Record, array, count, digest, iso_ms, obj, string, usage
from ._workspace import workspace_hash, worktree_path

_INSTRUCTION_HEADER = re.compile(r"(?m)^(?:#{1,6}\s+)?([\w.-]+\.md) instructions\b")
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
            (
                value
                for value in array(payload.get("runtime_workspace_roots"))
                if isinstance(value, str)
            ),
            None,
        )
    if kind == "turn_context":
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
            worktree=True if worktree else None,
            worktree_trigger="workspace_path" if worktree else None,
        )
    if changed or not state.get("emitted") or kind == "session_meta":
        _emit_provenance(store, thread, state)
    state["emitted"] = True
    if kind == "event_msg":
        _event(store, payload, state, thread, timestamp, key, index)
    elif kind == "response_item":
        _response(store, payload, state, thread, timestamp, locator)
    elif kind == "compacted":
        store.span(
            Span(
                record_id(store, key, index, "compaction"),
                thread,
                "codex",
                "compaction",
                timestamp,
                locator,
            )
        )


def _event(
    store: Store,
    payload: Record,
    state: Record,
    thread: str,
    timestamp: int,
    key: str,
    index: int,
) -> None:
    event_type = payload.get("type")
    locator = f"{key}:{index}"
    if event_type == "item_completed":
        completed(store, obj(payload.get("item")), state, thread, timestamp, locator)
    elif event_type == "token_count":
        tokens = usage(obj(obj(payload.get("info")).get("last_token_usage")), _TOKENS)
        if tokens:
            store.span(
                Span(
                    record_id(store, key, index, "usage"),
                    thread,
                    "codex",
                    "llm",
                    timestamp,
                    locator,
                    turn_id=string(state.get("turn")),
                    requested_model=string(state.get("model")),
                    executed_model=string(payload.get("model")),
                    tokens=tokens,
                )
            )
    elif event_type == "task_complete":
        turn = string(payload.get("turn_id")) or string(state.get("turn"))
        duration = count(payload.get("duration_ms"))
        store.span(
            Span(
                digest([thread, "turn", turn or locator]),
                thread,
                "codex",
                "turn",
                max(0, timestamp - duration) if duration is not None else timestamp,
                locator,
                turn_id=turn,
                duration_ms=duration,
            )
        )


def _track_call(payload: Record, state: Record, thread: str, locator: str) -> None:
    kind = payload.get("type")
    call_id = string(payload.get("call_id")) or string(payload.get("id"))
    if kind in ("custom_tool_call", "function_call"):
        open_calls = obj(state.get("open_calls"))
        open_calls[call_id or locator] = digest([thread, "tool", call_id or locator])
        state["open_calls"] = open_calls
    elif kind in ("custom_tool_call_output", "function_call_output") and call_id:
        obj(state.get("open_calls")).pop(call_id, None)


def _response(
    store: Store,
    payload: Record,
    state: Record,
    thread: str,
    timestamp: int,
    locator: str,
) -> None:
    kind = payload.get("type")
    call_id = string(payload.get("call_id")) or string(payload.get("id"))
    span_id = digest([thread, "tool", call_id or locator])
    if kind in ("custom_tool_call", "function_call"):
        args = payload.get("arguments", payload.get("input"))
        store.span(
            Span(
                span_id,
                thread,
                "codex",
                "tool",
                timestamp,
                locator,
                turn_id=string(state.get("turn")),
                tool_name=string(payload.get("name")),
                tool_args_hash=digest(args) if args is not None else None,
            ),
            keep_first=True,
        )
        store.clear_file_ops(span_id)
    elif kind in ("custom_tool_call_output", "function_call_output") and call_id:
        body = output_text(payload.get("output"))
        row = store.db.execute(
            "SELECT result_repr, exit_code FROM spans WHERE span_id=?", (span_id,)
        ).fetchone()
        if row and row["result_repr"] != "structured" and row["exit_code"] is None:
            code = result_exit_code(body)
            failed = payload.get("status") == "failed" or code not in (0, None)
            store.finish_tool(
                span_id,
                timestamp,
                normalize_error_hash(body, code) if failed else None,
                exit_code=code,
                **result_fields(body),
            )
    elif kind == "message" and payload.get("role") in ("user", "assistant"):
        role = str(payload["role"])
        store.span(
            Span(
                digest([thread, role, string(payload.get("id")) or locator]),
                thread,
                "codex",
                "user" if role == "user" else "assistant_message",
                timestamp,
                locator,
                turn_id=string(state.get("turn")),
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
                {v for v in array(state.get("delivered")) if isinstance(v, str)}
                | {"AGENTS.md"}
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
            {v for v in array(state.get("delivered")) if isinstance(v, str)}
            | set(_INSTRUCTION_HEADER.findall(text))
        )
        return True
    return False


def _emit_provenance(store: Store, thread: str, state: Record) -> None:
    delivered = [
        value for value in array(state.get("delivered")) if isinstance(value, str)
    ]
    if any(
        key in state for key in ("meta", "system", "catalog", "delivered")
    ) or store.instructions.get("codex"):
        store.provenance(
            thread,
            "codex",
            system=string(state.get("system")),
            meta=string(state.get("meta")),
            available=array(state.get("catalog")) if "catalog" in state else None,
            delivered=delivered if "delivered" in state else None,
        )
