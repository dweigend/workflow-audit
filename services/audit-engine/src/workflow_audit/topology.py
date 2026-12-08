from collections import Counter, defaultdict, deque
from collections.abc import Iterator
from dataclasses import dataclass

from .config import Settings
from .telemetry import Delegation, Signal, Snapshot, Span, ref


@dataclass(frozen=True)
class Forest:
    children: dict[str, list[Delegation]]
    parents: dict[str, Delegation]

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
    explicit = snapshot.delegations
    inferred = [
        Delegation(thread.id, thread.parent_id, thread.id, None, None)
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

    for event in [*explicit, *inferred]:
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
    return Forest(dict(children), parents)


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


def inspect_topology(
    snapshot: Snapshot,
    forest: Forest,
    settings: Settings,
    start_ms: int,
    end_ms: int,
) -> Iterator[Signal]:
    rules = settings.overlay.rules
    delegates = Counter()
    evidence = defaultdict(list)
    counted = set()
    for delegation in [*snapshot.delegations, *forest.parents.values()]:
        key = (delegation.parent, delegation.child)
        if key in counted or delegation.parent not in snapshot.threads:
            continue
        counted.add(key)
        if delegation.started_ms is None or delegation.started_ms >= start_ms:
            delegates[delegation.parent] += 1
            evidence[delegation.parent].append(ref(delegation.parent, delegation.id))
    for parent, count in delegates.items():
        if count > rules.delegation_fan_out:
            yield Signal(
                "delegation-fan-out",
                "orchestration",
                parent,
                f"{count} delegates exceeded the fan-out limit of {rules.delegation_fan_out}.",
                evidence[parent],
            )
    for thread_id, spans in snapshot.spans.items():
        yield from _limits(thread_id, spans, snapshot, forest, settings)
    yield from _worktrees(snapshot, rules.worktrees_per_project, start_ms, end_ms)
    yield from _handoffs(snapshot, rules.handoff_min_reduction)
