from typing import Annotated, Literal

from pydantic import Field

from ._wire import WireInt, WireModel

type CheckResult = Literal["passed", "failed", "skipped", "unknown"]


class Revision(WireModel):
    candidate_sha: str
    base_sha: str
    diff_sha256: str


class ProfileRef(WireModel):
    profile_id: str
    profile_version: WireInt


class EvidenceRef(WireModel):
    thread_id: str
    evidence_id: str


class _Evidence(WireModel):
    id: str


class TraceEvidence(_Evidence):
    kind: Literal["trace"]
    locator: str
    detail: str | None = None


class ArtifactEvidence(_Evidence):
    kind: Literal["artifact"]
    artifact_id: str
    sha256: str


class _ModelEvidence(_Evidence):
    model: str
    locator: str


class ModelRequestEvidence(_ModelEvidence):
    kind: Literal["model_request"]


class ModelExecutionEvidence(_ModelEvidence):
    kind: Literal["model_execution"]


class _RevisionEvidence(_Evidence):
    revision: Revision


class VerificationEvidence(_RevisionEvidence):
    kind: Literal["verification"]
    command: str
    result: CheckResult
    exit_code: WireInt | None = None
    detail: str | None = None


class CiEvidence(_RevisionEvidence):
    kind: Literal["ci"]
    expected_head_sha: str
    observed_head_sha: str
    check: str
    result: CheckResult
    locator: str | None = None


class TargetedProbeEvidence(_RevisionEvidence):
    kind: Literal["targeted_probe"]
    probe: str
    result: CheckResult
    detail: str | None = None


class CodeInferenceEvidence(_RevisionEvidence):
    kind: Literal["code_inference"]
    detail: str
    locator: str | None = None


Evidence = Annotated[
    TraceEvidence
    | ArtifactEvidence
    | ModelRequestEvidence
    | ModelExecutionEvidence
    | VerificationEvidence
    | CiEvidence
    | TargetedProbeEvidence
    | CodeInferenceEvidence,
    Field(discriminator="kind"),
]
