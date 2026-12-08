from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from workflow_audit_contracts import ModelExecutionEvidence, ModelRequestEvidence

from .config import Rules
from .telemetry import Signal, Snapshot, Span, ref

_READ_TOOLS = {
    "browse",
    "fetch",
    "find",
    "get",
    "glob",
    "grep",
    "list",
    "ls",
    "open",
    "read",
    "read_file",
    "rg",
    "search",
    "stat",
    "web_search",
}
_WRITE_TOOLS = {
    "apply_patch",
    "create",
    "delete",
    "edit",
    "mkdir",
    "move",
    "patch",
    "remove",
    "replace",
    "rm",
    "save",
    "update",
    "write",
    "write_file",
}


@dataclass(frozen=True)
class BackEdge:
    first: Span
    last: Span


def _signal(
    rule: str, category: str, message: str, *spans: Span, waste: int = 0
) -> Signal:
    return Signal(
        rule,
        category,
        spans[-1].thread_id,
        message,
        [ref for span in spans for ref in span.refs],
        waste_tokens=waste,
    )


def _cache_ratio(span: Span) -> float | None:
    if span.input_tokens is None or span.cache_read_tokens is None:
        return None
    prompt = span.prompt_tokens()
    return span.cache_read_tokens / prompt if prompt > 0 else None


def _turn_context(spans: list[Span]) -> Iterator[tuple[Span, int | None]]:
    turns: dict[str, tuple[Span, int | None]] = {}
    for span in spans:
        change = span.metadata.get("contextDeltaTokens")
        if span.context_tokens is None and type(change) is not int:
            continue
        key = span.wire.turn_id or span.id
        prior = turns.get(key)
        explicit = change if type(change) is int else prior[1] if prior else None
        context_span = (
            span if span.context_tokens is not None or not prior else prior[0]
        )
        turns[key] = (context_span, explicit)
    yield from turns.values()


def turn_context_deltas(spans: list[Span]) -> Iterator[tuple[Span, int | None]]:
    previous_context: Span | None = None
    for span, explicit in _turn_context(spans):
        delta = explicit
        if (
            delta is None
            and previous_context
            and previous_context.context_tokens is not None
            and span.context_tokens is not None
        ):
            delta = span.context_tokens - previous_context.context_tokens
        yield span, delta
        previous_context = span


def _token_signals(
    spans: list[Span], context_deltas: list[tuple[Span, int | None]], rules: Rules
) -> Iterator[Signal]:
    previous: tuple[Span, float] | None = None
    for span in spans:
        ratio = _cache_ratio(span)
        if ratio is not None:
            if previous and previous[1] - ratio >= rules.cache_ratio_drop:
                yield _signal(
                    "cache-bust",
                    "tokens",
                    f"Cache-read ratio fell from {previous[1]:.0%} to {ratio:.0%}.",
                    previous[0],
                    span,
                    waste=round(span.prompt_tokens() * (previous[1] - ratio)),
                )
            previous = (span, ratio)
        output = span.output_tokens or 0
        if span.tool_name and output > rules.oversized_tool_output_tokens:
            yield _signal(
                "oversized-tool-output",
                "tokens",
                f"Tool output reached {output:,} tokens.",
                span,
                waste=output - rules.oversized_tool_output_tokens,
            )
    previous_context: Span | None = None
    previous_delta: int | None = None
    for span, delta in context_deltas:
        if delta is not None:
            baseline = max(previous_delta or 0, 0)
            if delta - baseline >= rules.context_spike_tokens:
                evidence = (previous_context, span) if previous_context else (span,)
                yield _signal(
                    "context-bloat",
                    "tokens",
                    f"Turn context grew by {delta:,} tokens (previous growth {baseline:,}).",
                    *evidence,
                    waste=delta - baseline,
                )
            previous_delta = delta
        previous_context = span


def _access(span: Span) -> Literal["read", "write", "unknown"]:
    mode = span.metadata.get("toolAccess")
    if mode == "read":
        return "read"
    if mode == "write":
        return "write"
    if mode == "unknown":
        return "unknown"
    name = (span.tool_name or "").casefold().replace("-", "_").split(".")[-1]
    if span.wire.kind in {"write", "edit"} or name in _WRITE_TOOLS:
        return "write"
    if span.wire.kind in {"read", "fetch"} or name in _READ_TOOLS:
        return "read"
    if name.startswith(("read_", "get_", "list_", "search_", "fetch_")):
        return "read"
    if name.startswith(("write_", "create_", "update_", "delete_", "edit_")):
        return "write"
    return "unknown"


def _cycles(
    spans: list[Span],
    width: int,
) -> Iterator[tuple[Signal, BackEdge]]:
    reads: dict[tuple[str, str], Span] = {}
    errors: dict[str, dict[str, Span]] = {}
    calls: list[tuple[tuple[str, str], Span]] = []
    for span in spans:
        access = _access(span)
        if access == "write" or (span.tool_name and access == "unknown"):
            reads.clear()
        if span.tool_name and span.tool_args_hash:
            key = (span.tool_name, span.tool_args_hash)
            if access == "read" and not span.error_hash:
                if prior := reads.get(key):
                    yield (
                        _signal(
                            "duplicate-fetch",
                            "loops",
                            f"Repeated {span.tool_name} fetch.",
                            prior,
                            span,
                            waste=span.output_tokens or 0,
                        ),
                        BackEdge(prior, span),
                    )
                reads[key] = span
        if span.tool_name and not span.tool_args_hash:
            # Unknown arguments break the sequence. Repeated failures are
            # detected independently by error-stagnation.
            calls.clear()
        if span.tool_name and span.tool_args_hash:
            calls.append(((span.tool_name, span.tool_args_hash), span))
            if len(calls) > 2 * width:
                del calls[0]
            for size in range(2, min(width, len(calls) // 2) + 1):
                prefix = calls[-2 * size : -size]
                suffix = calls[-size:]
                if [item[0] for item in prefix] == [item[0] for item in suffix]:
                    first = prefix[0][1]
                    yield (
                        _signal(
                            "tool-cycle",
                            "loops",
                            f"Repeated {size}-call tool sequence.",
                            first,
                            span,
                        ),
                        BackEdge(first, span),
                    )
                    break
        operation = span.tool_name or span.wire.kind
        if span.error_hash:
            failures = errors.setdefault(operation, {})
            if prior := failures.get(span.error_hash):
                yield (
                    _signal(
                        "error-stagnation",
                        "loops",
                        "The same error recurred.",
                        prior,
                        span,
                    ),
                    BackEdge(prior, span),
                )
            failures[span.error_hash] = span
        else:
            errors.pop(operation, None)


def inspect_thread(
    spans: list[Span], context_deltas: list[tuple[Span, int | None]], rules: Rules
) -> tuple[list[Signal], list[BackEdge]]:
    signals = list(_token_signals(spans, context_deltas, rules))
    edges = []
    for signal, edge in _cycles(spans, rules.tool_cycle_max_width):
        signals.append(signal)
        edges.append(edge)
    for span in spans:
        wire = span.wire
        requested, executed = wire.requested_model, wire.executed_model
        if requested and executed and requested != executed:
            evidence = []
            observed = set()
            for item in wire.evidence:
                if (
                    isinstance(item, ModelRequestEvidence) and item.model == requested
                ) or (
                    isinstance(item, ModelExecutionEvidence) and item.model == executed
                ):
                    observed.add(item.kind)
                    evidence.append(ref(span.thread_id, item.id))
            if observed == {"model_request", "model_execution"}:
                signals.append(
                    Signal(
                        "model-mismatch",
                        "orchestration",
                        span.thread_id,
                        f"Requested model {requested} differs from executed model {executed}.",
                        evidence,
                    )
                )
        if wire.kind in {
            "interrupt",
            "user_interrupt",
            "approval_rejected",
            "correction_turn",
        }:
            signals.append(
                _signal(
                    "user-friction",
                    "friction",
                    wire.kind.replace("_", " ").capitalize() + ".",
                    span,
                )
            )
    return signals, edges


def friction(snapshot: Snapshot) -> Iterator[Signal]:
    for event in snapshot.guards:
        thread_id = event.thread_id or "guard:unattributed"
        yield Signal(
            "guard-hit",
            "friction",
            thread_id,
            f"Guard {event.level}: {event.kind or 'unspecified'}.",
            [ref(thread_id, event.id)],
            "error" if event.level == "stop" else "warning",
        )
    for revert in snapshot.reverts:
        thread_id = f"git:{revert.repo}"
        yield Signal(
            "git-revert",
            "friction",
            thread_id,
            "Git revert recorded.",
            [ref(thread_id, revert.sha)],
        )
