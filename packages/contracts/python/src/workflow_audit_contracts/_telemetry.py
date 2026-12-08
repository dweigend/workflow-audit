from typing import Literal, Self

from pydantic import model_validator

from ._evidence import Evidence, EvidenceRef, ProfileRef, Revision
from ._graph import GraphIR
from ._wire import Contract, WireInt, WireModel


class TokenUsage(WireModel):
    input_tokens: WireInt | None = None
    input_includes_cache: bool | None = None
    output_tokens: WireInt | None = None
    cache_read_tokens: WireInt | None = None
    cache_write_tokens: WireInt | None = None
    reasoning_tokens: WireInt | None = None


class NormalizedSpan(Contract):
    id: str
    thread_id: str
    source_id: str
    kind: str
    started_at_ms: WireInt
    evidence: list[Evidence]
    parent_span_id: str | None = None
    turn_id: str | None = None
    duration_ms: WireInt | None = None
    requested_model: str | None = None
    executed_model: str | None = None
    token_usage: TokenUsage | None = None
    revision: Revision | None = None


class ThreadSummary(Contract):
    thread_id: str
    source_id: str
    harness: str
    started_at_ms: WireInt
    span_count: WireInt
    title: str | None = None
    ended_at_ms: WireInt | None = None
    token_usage: TokenUsage | None = None


class OrchestrationLink(WireModel):
    parent_thread_id: str
    child_thread_id: str


class ReviewRecord(WireModel):
    profile: ProfileRef
    evidence_refs: list[EvidenceRef]
    revision: Revision | None = None
    expected_head_sha: str | None = None
    verdict: str | None = None


class TechnicalStop(WireModel):
    thread_id: str
    reason: str
    evidence_refs: list[EvidenceRef]


class OrchestrationTree(Contract):
    root_thread_id: str
    threads: list[ThreadSummary]
    delegations: list[OrchestrationLink]
    graph: GraphIR
    reviews: list[ReviewRecord] | None = None
    technical_stops: list[TechnicalStop] | None = None

    @model_validator(mode="after")
    def _validate_topology(self) -> Self:
        children: dict[str, list[str]] = {
            thread.thread_id: [] for thread in self.threads
        }
        root = self.root_thread_id
        if len(children) != len(self.threads) or root not in children:
            raise ValueError(
                "Orchestration threads must have unique IDs and include the root"
            )

        linked = {root}
        for link in self.delegations:
            parent, child = link.parent_thread_id, link.child_thread_id
            if parent not in children or child not in children:
                raise ValueError("Delegation references an unknown thread")
            if child in linked:
                raise ValueError(
                    "Delegation assigns a parent to the root or repeats a child"
                )
            linked.add(child)
            children[parent].append(child)

        # With one incoming link per child and none to the root, traversal cannot cycle.
        pending = [root]
        reached = 0
        while pending:
            thread_id = pending.pop()
            reached += 1
            pending.extend(children[thread_id])
        if reached != len(children):
            raise ValueError(
                "Every orchestration thread must be reachable from the root"
            )
        return self


class AuditFinding(Contract):
    id: str
    rule_id: str
    thread_id: str
    severity: Literal["info", "warning", "error"]
    message: str
    evidence_refs: list[EvidenceRef]
    profile: ProfileRef | None = None
