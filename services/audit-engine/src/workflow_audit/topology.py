from collections import defaultdict, deque
from collections.abc import Iterator
from dataclasses import dataclass

from .config import Settings
from .telemetry import Delegation, Signal, Snapshot, Span, ref


@dataclass(frozen=True)
class Forest:
    children: dict[str, list[Delegation]]
    parents: dict[str, Delegation]
    delegation_events: dict[str, list[Delegation]]

    def members(self, root: str) -> list[str]:
        included = [root]
        pending = deque([root])
        while pending:
            for event in self.children.get(pending.popleft(), []):
                included.append(event.child)
                pending.append(event.child)
        return included


def build_forest(snapshot: Snapshot) -> Forest:
    parents: dict[str, Delegation] = {}
    children: dict[str, list[Delegation]] = defaultdict(list)
    delegation_events: dict[str, list[Delegation]] = defaultdict(list)
    for event in snapshot.delegations:
        if event.parent in snapshot.threads and event.child in snapshot.threads:
            delegation_events[event.parent].append(event)
    inferred = [
        Delegation(
            thread.id,
            thread.parent_id,
            thread.id,
            role=None,
            started_ms=thread.summary.started_at_ms,
            completed_ms=thread.summary.ended_at_ms,
        )
        for thread in snapshot.threads.values()
        if thread.parent_id
    ]
    representatives: dict[str, str] = {}

    def representative(node: str) -> str:
        root = node
        while root in representatives:
            root = representatives[root]
        while node in representatives:
            next_node = representatives[node]
            representatives[node] = root
            node = next_node
        return root

    for event in [*snapshot.delegations, *inferred]:
        parent, child = event.parent, event.child
        if (
            child in parents
            or parent not in snapshot.threads
            or child not in snapshot.threads
        ):
            continue
        parent_root, child_root = representative(parent), representative(child)
        if parent_root != child_root:
            representatives[child_root] = parent_root
            parents[child] = event
            children[parent].append(event)
    return Forest(dict(children), parents, dict(delegation_events))


def _limits(
    thread_id: str,
    spans: list[Span],
    snapshot: Snapshot,
    forest: Forest,
    settings: Settings,
) -> Iterator[Signal]:
    harness = snapshot.threads[thread_id].summary.harness
    rules = settings.overlay.rules
    budget = next(
        (
            budget
            for budget in settings.profile.harness_budgets
            if budget.harness == harness
        ),
        None,
    )
    context_limit = (
        rules.orchestrator_context_tokens
        if thread_id in forest.children
        else rules.child_context_tokens
        if thread_id in forest.parents
        else None
    )
    if budget and budget.max_context_tokens is not None:
        context_limit = (
            min(context_limit, budget.max_context_tokens)
            if context_limit is not None
            else budget.max_context_tokens
        )
    peak = max(spans, key=lambda span: span.context_tokens or 0, default=None)
    if (
        peak
        and context_limit is not None
        and (peak.context_tokens or 0) > context_limit
    ):
        yield Signal(
            "context-limit",
            "orchestration",
            thread_id,
            f"Context reached {peak.context_tokens:,} tokens against a {context_limit:,} limit.",
            peak.refs,
        )
    turns: dict[str, Span] = {}
    for span in spans:
        if span.wire.turn_id or span.wire.kind == "turn":
            turns.setdefault(span.wire.turn_id or span.id, span)
    if thread_id in forest.children and len(turns) > rules.orchestrator_turns:
        first_over = list(turns.values())[rules.orchestrator_turns]
        yield Signal(
            "orchestrator-turn-limit",
            "orchestration",
            thread_id,
            f"Observed {len(turns)} orchestrator turns against a {rules.orchestrator_turns} limit.",
            first_over.refs,
        )


def _worktrees(
    snapshot: Snapshot, limit: int, start_ms: int, end_ms: int
) -> Iterator[Signal]:
    projects: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for thread in snapshot.threads.values():
        if not (thread.worktree and thread.project_key):
            continue
        since = max(start_ms, thread.summary.started_at_ms)
        until = min(end_ms, thread.summary.ended_at_ms or end_ms)
        if since <= until:
            projects[thread.project_key].extend(
                [(since, 1, thread.id), (until + 1, -1, thread.id)]
            )
    for events in projects.values():
        active: dict[str, None] = {}
        peak: list[str] = []
        for _, change, thread_id in sorted(events):
            if change == 1:
                active[thread_id] = None
                if len(active) > max(len(peak), limit):
                    peak = list(active)
            else:
                del active[thread_id]
        if peak:
            yield Signal(
                "worktree-proliferation",
                "orchestration",
                peak[-1],
                f"{len(peak)} concurrent worktree threads exceeded the per-project limit of {limit}.",
                [ref(thread_id, thread_id) for thread_id in peak],
            )


def _handoffs(snapshot: Snapshot, minimum: float) -> Iterator[Signal]:
    for transfer in snapshot.transfers:
        if transfer.kind != "context_handoff":
            continue
        evidence = [ref(transfer.source, transfer.id)]
        if (transfer.status or "").casefold() in {
            "failed",
            "error",
            "cancelled",
            "canceled",
        }:
            yield Signal(
                "handoff-failed",
                "orchestration",
                transfer.source,
                "Handoff failed.",
                evidence,
            )
        elif transfer.delta is not None and transfer.before and transfer.before > 0:
            reduction = -transfer.delta / transfer.before
            yield Signal(
                "handoff-effectiveness",
                "orchestration",
                transfer.source,
                f"Handoff context changed by {transfer.delta:+,} tokens ({reduction:.0%} reduction).",
                evidence,
                "warning" if reduction < minimum else "info",
            )


def _delegated_review_rounds(
    parent: str,
    events: Iterator[Delegation],
    snapshot: Snapshot,
    start_ms: int,
    end_ms: int,
) -> Iterator[Signal]:
    intervals: list[tuple[int, int, str]] = []
    for event in events:
        started = event.started_ms
        completed = end_ms if event.completed_ms is None else event.completed_ms
        reviews = [
            span
            for span in snapshot.spans.get(event.child, [])
            if span.wire.kind in {"review", "council_seat", "review_verdict"}
            and (started is None or started <= span.wire.started_at_ms)
            and span.wire.started_at_ms <= completed
        ]
        if (event.role or "").casefold() not in {
            "review",
            "reviewer",
            "council_seat",
        } and not reviews:
            continue
        if started is None and reviews:
            started = reviews[0].wire.started_at_ms
        if started is not None:
            first, last = max(started, start_ms), min(completed, end_ms)
            if first <= last:
                intervals.append((first, last, event.id))
    rounds = 0
    until = -1
    for started, completed, _ in sorted(intervals):
        if started > until:
            rounds += 1
        until = max(until, completed)
    if rounds:
        yield Signal(
            "delegated-review-rounds",
            "orchestration",
            parent,
            f"Observed {rounds} delegated review rounds from {len(intervals)} review delegates.",
            [ref(parent, event_id) for _, _, event_id in sorted(intervals)],
            "info",
        )


def _delegations(
    snapshot: Snapshot, forest: Forest, limit: int, start_ms: int, end_ms: int
) -> Iterator[Signal]:
    delegates: dict[str, list[Delegation]] = defaultdict(list)
    counted: set[tuple[str, str]] = set()
    explicit: dict[str, dict[str, Delegation]] = defaultdict(dict)
    for event in snapshot.delegations:
        if event.parent in snapshot.threads:
            explicit[event.parent][event.id] = event
    for event in [*snapshot.delegations, *forest.parents.values()]:
        key = (event.parent, event.child)
        if key in counted or event.parent not in snapshot.threads:
            continue
        started = start_ms if event.started_ms is None else event.started_ms
        completed = end_ms if event.completed_ms is None else event.completed_ms
        if max(started, start_ms) > min(completed, end_ms):
            continue
        counted.add(key)
        delegates[event.parent].append(event)
    for parent in dict.fromkeys([*delegates, *snapshot.spans]):
        events = delegates.get(parent, [])
        evidence = [ref(parent, event.id) for event in events]
        span_refs = [
            ref(parent, span.id)
            for span in snapshot.spans.get(parent, [])
            if span.wire.kind in {"delegate", "subagent"}
        ]
        # A spawn can appear in both sources without a common ID.
        evidence = max(evidence, span_refs, key=len)
        if len(evidence) > limit:
            yield Signal(
                "delegation-fan-out",
                "orchestration",
                parent,
                f"{len(evidence)} delegates exceeded the fan-out limit of {limit}.",
                evidence,
            )
    for parent, events_by_id in explicit.items():
        yield from _delegated_review_rounds(
            parent, iter(events_by_id.values()), snapshot, start_ms, end_ms
        )


def inspect_topology(
    snapshot: Snapshot,
    forest: Forest,
    settings: Settings,
    start_ms: int,
    end_ms: int,
) -> Iterator[Signal]:
    rules = settings.overlay.rules
    yield from _delegations(
        snapshot, forest, rules.delegation_fan_out, start_ms, end_ms
    )
    for thread_id, spans in snapshot.spans.items():
        yield from _limits(thread_id, spans, snapshot, forest, settings)
    yield from _worktrees(snapshot, rules.worktrees_per_project, start_ms, end_ms)
    yield from _handoffs(snapshot, rules.handoff_min_reduction)
