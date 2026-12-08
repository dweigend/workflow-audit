from ._jsonl import record_id
from ._store import Span, Store
from ._values import Record, count, digest, iso_ms, obj, string, usage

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
    if kind == "turn_context":
        state["model"] = string(payload.get("model"))
        state["turn"] = string(payload.get("turn_id")) or string(
            payload.get("root_turn_id")
        )
    if timestamp is None or not store.includes(timestamp):
        return
    thread = f"{store.source_id}:{string(state.get('session')) or key}"
    locator = f"{key}:{index}"
    if kind == "session_meta":
        store.thread(
            thread, "codex", count(state.get("started")) or timestamp, timestamp
        )
    elif kind == "event_msg":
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
    if event_type == "token_count":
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
    elif kind in ("custom_tool_call_output", "function_call_output") and call_id:
        store.finish_tool(span_id, timestamp)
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
