import json
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from workflow_audit_contracts import (
    EvidenceRef,
    NormalizedSpan,
    ThreadSummary,
    TraceEvidence,
)

type Severity = Literal["info", "warning", "error"]


def ref(thread_id: str, evidence_id: str) -> EvidenceRef:
    return EvidenceRef.model_validate(
        {"threadId": thread_id, "evidenceId": evidence_id}
    )


@dataclass(frozen=True, slots=True)
class TraceSpan:
    """Fields used by the audit for an ordinary M1 span with one trace locator."""

    id: str
    thread_id: str
    kind: str
    started_at_ms: int
    evidence_id: str
    parent_span_id: str | None
    turn_id: str | None
    requested_model: str | None
    executed_model: str | None
    input_includes_cache: bool | None = None
    evidence: ClassVar[tuple[()]] = ()
    revision: ClassVar[None] = None


@dataclass(frozen=True, slots=True)
class Span:
    wire: NormalizedSpan | TraceSpan
    harness: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    context_tokens: int | None = None
    tool_name: str | None = None
    tool_args_hash: str | None = None
    error_hash: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.wire.id

    @property
    def thread_id(self) -> str:
        return self.wire.thread_id

    def prompt_tokens(self) -> int:
        fresh_or_total = self.input_tokens or 0
        cached = (self.cache_read_tokens or 0) + (self.cache_write_tokens or 0)
        if isinstance(self.wire, TraceSpan):
            includes_cache = self.wire.input_includes_cache
        else:
            usage = self.wire.token_usage
            includes_cache = usage.input_includes_cache if usage is not None else None
        if includes_cache is None:
            includes_cache = self.metadata.get(
                "inputIncludesCache", self.harness in {"codex", "antigravity"}
            )
        return (
            max(fresh_or_total, cached)
            if includes_cache is True
            else fresh_or_total + cached
        )

    @property
    def refs(self) -> list[EvidenceRef]:
        # Span and evidence IDs come from the ingest wire contract.
        if isinstance(self.wire, TraceSpan):
            return [
                EvidenceRef.model_construct(
                    thread_id=self.thread_id, evidence_id=self.wire.evidence_id
                )
            ]
        return [
            EvidenceRef.model_construct(thread_id=self.thread_id, evidence_id=entry.id)
            for entry in self.wire.evidence
        ] or [
            EvidenceRef.model_construct(thread_id=self.thread_id, evidence_id=self.id)
        ]


def trace_metadata(entry: TraceEvidence) -> dict[str, object]:
    if not entry.detail or not entry.detail.lstrip().startswith("{"):
        return {}
    try:
        payload = json.loads(entry.detail)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def span_metadata(wire: NormalizedSpan) -> dict[str, object]:
    result: dict[str, object] = {}
    for entry in wire.evidence:
        if isinstance(entry, TraceEvidence):
            result.update(trace_metadata(entry))
    return result


@dataclass(frozen=True)
class Thread:
    summary: ThreadSummary
    parent_id: str | None
    project_key: str | None
    worktree: bool
    updated_at_ms: int

    @property
    def id(self) -> str:
        return self.summary.thread_id


@dataclass(frozen=True)
class Delegation:
    id: str
    parent: str
    child: str
    role: str | None
    started_ms: int | None
    completed_ms: int | None = None


@dataclass(frozen=True)
class Transfer:
    id: str
    kind: str
    source: str
    target: str | None
    status: str | None
    before: int | None
    after: int | None

    @property
    def delta(self) -> int | None:
        if self.before is not None and self.after is not None:
            return self.after - self.before
        return None


@dataclass(frozen=True)
class Guard:
    id: str
    level: str
    thread_id: str | None
    kind: str | None


@dataclass(frozen=True)
class Revert:
    repo: str
    sha: str
    committed_ms: int


@dataclass(frozen=True)
class Snapshot:
    threads: dict[str, Thread]
    spans: dict[str, list[Span]]
    delegations: list[Delegation]
    transfers: list[Transfer]
    guards: list[Guard]
    reverts: list[Revert]
    active_ids: set[str]


@dataclass(frozen=True)
class Signal:
    rule: str
    category: str
    thread_id: str
    message: str
    refs: list[EvidenceRef]
    severity: Severity = "warning"
    profile_key: tuple[str, int] | None = None
    waste_tokens: int = 0
