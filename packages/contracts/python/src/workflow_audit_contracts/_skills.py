from typing import Literal

from ._evidence import EvidenceRef, Revision
from ._graph import GraphIR
from ._wire import Contract, WireInt, WireModel


class SkillArtifact(WireModel):
    id: str
    kind: Literal["skill", "instructions", "mcp_config"]
    path: str
    sha256: str
    git_sha: str | None = None
    name: str | None = None
    harness: str | None = None


class SkillArtifactManifest(Contract):
    id: str
    captured_at_ms: WireInt
    artifacts: list[SkillArtifact]


class SkillUsageSignal(Contract):
    artifact_id: str
    thread_id: str
    stage: Literal["mentioned", "loaded", "followed"]
    evidence_refs: list[EvidenceRef]


class SkillDiffCandidate(Contract):
    id: str
    artifact_id: str
    base_sha256: str
    patch: str
    evidence_refs: list[EvidenceRef]
    revision: Revision | None = None


class EvalCriterion(WireModel):
    id: str
    description: str


class EvalCase(Contract):
    id: str
    input: str
    criteria: list[EvalCriterion]
    artifact_id: str | None = None
    candidate_id: str | None = None
    expected_graph: GraphIR | None = None
    evidence_refs: list[EvidenceRef] | None = None
