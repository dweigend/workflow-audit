from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import chain

from workflow_audit_contracts import EvidenceRef

from .config import Settings
from .telemetry import Delegation, Severity, Signal, Snapshot, Span, ref


@dataclass(frozen=True)
class Forest:
    children: dict[str, list[Delegation]]
    parents: dict[str, Delegation]
    delegation_events: dict[str, list[Delegation]]

    def members(self, root: str) -> list[str]:
        included = [root]
        # Append each level in parent order while walking the existing queue.
        for parent in included:
            included.extend(event.child for event in self.children.get(parent, ()))
        return included


def _signal(
    rule: str,
    thread: str,
    message: str,
    evidence: list[EvidenceRef],
    severity: Severity = "warning",
) -> Signal:
    return Signal(rule, "orchestration", thread, message, evidence, severity)


def build_forest(snapshot: Snapshot) -> Forest:
    parents: dict[str, Delegation] = {}
    children: dict[str, list[Delegation]] = defaultdict(list)
    delegation_events: dict[str, list[Delegation]] = defaultdict(list)

    def index_explicit() -> Iterator[Delegation]:
        for event in snapshot.delegations:
            if event.parent in snapshot.threads and event.child in snapshot.threads:
                delegation_events[event.parent].append(event)
                yield event

    inferred = (
        Delegation(
            thread.id,
            thread.parent_id,
            thread.id,
            role=None,
            started_ms=thread.summary.started_at_ms,
            completed_ms=thread.summary.ended_at_ms,
        )
        for thread in snapshot.threads.values()
        if thread.id in snapshot.threads
        and thread.parent_id
        and thread.parent_id in snapshot.threads
    )
    representatives: dict[str, str] = {}

    def representative(node: str) -> str:
        while node in representatives:
            parent = representatives[node]
            representatives[node] = representatives.get(parent, parent)
            node = representatives[node]
        return node

    for event in chain(index_explicit(), inferred):
        parent, child = event.parent, event.child
        if child in parents:
            continue
        parent_root, child_root = representative(parent), representative(child)
        if parent_root != child_root:
            representatives[child_root] = parent_root
            parents[child] = event
            children[parent].append(event)
    return Forest(dict(children), parents, dict(delegation_events))


def _limits(snapshot: Snapshot, forest: Forest, settings: Settings) -> Iterator[Signal]:
    # The first budget for a harness takes precedence.
    budgets = {
        budget.harness: budget.max_context_tokens
        for budget in reversed(settings.profile.harness_budgets)
    }
    rules = settings.overlay.rules
    turn_limit = rules.orchestrator_turns
    for thread, spans in snapshot.spans.items():
        budget = budgets.get(snapshot.threads[thread].summary.harness)
        orchestrator = thread in forest.children
        limits = [] if budget is None else [budget]
        if orchestrator:
            limits.append(rules.orchestrator_context_tokens)
        elif thread in forest.parents:
            limits.append(rules.child_context_tokens)
        if limits and spans:
            limit = min(limits)
            peak = max(spans, key=lambda span: span.context_tokens or 0)
            if (peak.context_tokens or 0) > limit:
                message = f"Context reached {peak.context_tokens:,} tokens against a {limit:,} limit."
                yield _signal("context-limit", thread, message, peak.refs)
        if not orchestrator:
            continue
        turns: dict[str, Span] = {}
        for span in spans:
            if span.wire.turn_id or span.wire.kind == "turn":
                turns.setdefault(span.wire.turn_id or span.id, span)
        if len(turns) > turn_limit:
            first_over = list(turns.values())[turn_limit]
            message = f"Observed {len(turns)} orchestrator turns against a {turn_limit} limit."
            yield _signal("orchestrator-turn-limit", thread, message, first_over.refs)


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
            yield _signal(
                "worktree-proliferation",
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
            yield _signal(
                "handoff-failed", transfer.source, "Handoff failed.", evidence
            )
            continue
        before, delta = transfer.before, transfer.delta
        if before is None or before <= 0 or delta is None:
            continue
        reduction = -delta / before
        message = (
            f"Handoff context changed by {delta:+,} tokens ({reduction:.0%} reduction)."
        )
        yield _signal(
            "handoff-effectiveness",
            transfer.source,
            message,
            evidence,
            "warning" if reduction < minimum else "info",
        )


_REVIEW_KINDS = {"review", "council_seat", "review_verdict"}
_REVIEW_ROLES = {"review", "reviewer", "council_seat"}


def _delegated_review_rounds(
    parent: str,
    events: Iterable[Delegation],
    review_starts: dict[str, list[int]],
    start_ms: int,
    end_ms: int,
) -> Iterator[Signal]:
    intervals: list[tuple[int, int, str]] = []
    for event in events:
        started, completed = event.started_ms, event.completed_ms
        completed = end_ms if completed is None else completed
        if started is None or (event.role or "").casefold() not in _REVIEW_ROLES:
            review = next(
                (
                    time
                    for time in review_starts.get(event.child, ())
                    if (started is None or started <= time) and time <= completed
                ),
                None,
            )
            if review is None:
                continue
            if started is None:
                started = review
        first, last = max(started, start_ms), min(completed, end_ms)
        if first <= last:
            intervals.append((first, last, event.id))
    intervals.sort()
    rounds = 0
    until = -1
    for started, completed, _ in intervals:
        if started > until:
            rounds += 1
        until = max(until, completed)
    if rounds:
        yield _signal(
            "delegated-review-rounds",
            parent,
            f"Observed {rounds} delegated review rounds from {len(intervals)} review delegates.",
            [ref(parent, event_id) for _, _, event_id in intervals],
            "info",
        )


def _delegations(
    snapshot: Snapshot, forest: Forest, limit: int, start_ms: int, end_ms: int
) -> Iterator[Signal]:
    delegates: dict[str, dict[str, Delegation]] = defaultdict(dict)
    explicit: dict[str, dict[str, Delegation]] = defaultdict(dict)

    def observed() -> Iterator[Delegation]:
        for event in snapshot.delegations:
            if event.parent in snapshot.threads:
                explicit[event.parent][event.id] = event
                yield event

    for event in chain(observed(), forest.parents.values()):
        started = start_ms if event.started_ms is None else event.started_ms
        completed = end_ms if event.completed_ms is None else event.completed_ms
        if event.parent in snapshot.threads and max(started, start_ms) <= min(
            completed, end_ms
        ):
            delegates[event.parent].setdefault(event.child, event)
    review_starts: dict[str, list[int]] = defaultdict(list)
    for parent in dict.fromkeys(chain(delegates, snapshot.spans)):
        evidence = [
            ref(parent, event.id) for event in delegates.get(parent, {}).values()
        ]
        span_refs = []
        for span in snapshot.spans.get(parent, []):
            if span.wire.kind in {"delegate", "subagent"}:
                span_refs.append(ref(parent, span.id))
            if span.wire.kind in _REVIEW_KINDS:
                review_starts[parent].append(span.wire.started_at_ms)
        # A spawn can appear in both sources without a common ID.
        evidence = max(evidence, span_refs, key=len)
        if len(evidence) > limit:
            yield _signal(
                "delegation-fan-out",
                parent,
                f"{len(evidence)} delegates exceeded the fan-out limit of {limit}.",
                evidence,
            )
    for parent, events in explicit.items():
        yield from _delegated_review_rounds(
            parent, events.values(), review_starts, start_ms, end_ms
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
    yield from _limits(snapshot, forest, settings)
    yield from _worktrees(snapshot, rules.worktrees_per_project, start_ms, end_ms)
    yield from _handoffs(snapshot, rules.handoff_min_reduction)
