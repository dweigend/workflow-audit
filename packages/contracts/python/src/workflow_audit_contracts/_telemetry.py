from typing import Literal

from ._evidence import Evidence, EvidenceRef, ProfileRef, Revision
from ._graph import GraphIR
from ._wire import Contract, WireInt, WireModel


class TokenUsage(WireModel):
    input_tokens: WireInt | None = None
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
    revision: Revision
    expected_head_sha: str
    evidence_refs: list[EvidenceRef]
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


class AuditFinding(Contract):
    id: str
    rule_id: str
    thread_id: str
    severity: Literal["info", "warning", "error"]
    message: str
    evidence_refs: list[EvidenceRef]
    profile: ProfileRef | None = None
