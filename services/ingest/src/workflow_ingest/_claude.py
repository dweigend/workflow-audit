from ._jsonl import record_id
from ._store import Span, Store
from ._values import Record, array, digest, iso_ms, obj, string, usage

_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_input_tokens",
    "cacheWriteTokens": "cache_creation_input_tokens",
}


def collect(store: Store, record: Record, state: Record, key: str, index: int) -> None:
    kind = record.get("type")
    timestamp = iso_ms(record.get("timestamp"))
    if timestamp is None or kind not in ("assistant", "user"):
        return
    session = string(record.get("sessionId")) or key
    thread = f"{store.source_id}:{session}"
    message = obj(record.get("message"))
    locator = f"{key}:{index}"
    if kind == "assistant":
        _assistant(store, record, message, thread, timestamp, locator)
    elif store.includes(timestamp):
        _user(store, record, message, thread, timestamp, key, index)


def _assistant(
    store: Store,
    record: Record,
    message: Record,
    thread: str,
    timestamp: int,
    locator: str,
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
            store.span(
                Span(
                    digest([thread, "tool", call_id]),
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


def _user(
    store: Store,
    record: Record,
    message: Record,
    thread: str,
    timestamp: int,
    key: str,
    index: int,
) -> None:
    content = array(message.get("content"))
    results = [obj(item) for item in content if obj(item).get("type") == "tool_result"]
    for result in results:
        call_id = string(result.get("tool_use_id"))
        if call_id:
            error = digest("tool_error") if result.get("is_error") is True else None
            store.finish_tool(digest([thread, "tool", call_id]), timestamp, error)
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
