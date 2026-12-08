from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from ._evidence import CheckResult, EvidenceRef, ProfileRef, Revision
from ._wire import Contract, WireInt, WireModel


class _Node(WireModel):
    id: str
    label: str


class _EvidenceNode(_Node):
    evidence_refs: list[EvidenceRef] | None = None


class UserNode(_EvidenceNode):
    kind: Literal["user"]


class LlmNode(_EvidenceNode):
    kind: Literal["llm"]
    span_id: str | None = None


class ToolNode(_EvidenceNode):
    kind: Literal["tool"]
    name: str | None = None
    span_id: str | None = None


class SkillLoadNode(_EvidenceNode):
    kind: Literal["skill_load"]
    artifact_id: str


class TriggerNode(_Node):
    kind: Literal["trigger"]


class DecisionNode(_Node):
    kind: Literal["decision"]


class GotchaNode(_Node):
    kind: Literal["gotcha"]


class VerifyGateNode(_EvidenceNode):
    kind: Literal["verify_gate"]
    result: CheckResult | None = None


class LoopClusterNode(_EvidenceNode):
    kind: Literal["loop_cluster"]
    iteration_count: WireInt
    member_ids: list[str] | None = None


class OrchestratorNode(_EvidenceNode):
    kind: Literal["orchestrator"]
    thread_id: str


class DelegateNode(_EvidenceNode):
    kind: Literal["delegate"]
    thread_id: str
    parent_thread_id: str
    role: str | None = None


class CouncilSeatNode(_EvidenceNode):
    kind: Literal["council_seat"]
    seat: str
    profile: ProfileRef
    revision: Revision | None = None
    verdict: str
    score: float | None = None
    thread_id: str | None = None


class _ThreadTransfer(_EvidenceNode):
    from_thread_id: str
    to_thread_id: str


class HandoffNode(_ThreadTransfer):
    kind: Literal["handoff"]


class ContextTransferNode(_ThreadTransfer):
    kind: Literal["context_transfer"]
    context_delta_tokens: WireInt | None = None


class ReviewInterviewNode(_Node):
    kind: Literal["review_interview"]
    thread_id: str
    question: str
    evidence_refs: list[EvidenceRef]
    user_decision: str
    follow_up_task: str


GraphNode = Annotated[
    UserNode
    | LlmNode
    | ToolNode
    | SkillLoadNode
    | TriggerNode
    | DecisionNode
    | GotchaNode
    | VerifyGateNode
    | LoopClusterNode
    | OrchestratorNode
    | DelegateNode
    | CouncilSeatNode
    | HandoffNode
    | ContextTransferNode
    | ReviewInterviewNode,
    Field(discriminator="kind"),
]


class DecisionBranch(WireModel):
    label: str
    condition: str


class GraphEdge(WireModel):
    from_: str = Field(alias="from")
    to: str
    kind: (
        Literal[
            "next",
            "delegates",
            "reviews",
            "hands_off",
            "transfers_context",
            "supports",
            "loops_to",
        ]
        | None
    ) = None
    label: str | None = None
    branch: DecisionBranch | None = None
    context_delta_tokens: WireInt | None = None


class GraphIR(Contract):
    nodes: list[GraphNode]
    edges: list[GraphEdge]

    @model_validator(mode="after")
    def _validate_topology(self) -> Self:
        node_ids = {node.id for node in self.nodes}
        if len(node_ids) != len(self.nodes):
            raise ValueError("Duplicate graph node ID")
        for edge in self.edges:
            if edge.from_ not in node_ids or edge.to not in node_ids:
                raise ValueError("Graph edge references an unknown node")
        for node in self.nodes:
            if (
                isinstance(node, LoopClusterNode)
                and node.member_ids is not None
                and any(
                    member not in node_ids or member == node.id
                    for member in node.member_ids
                )
            ):
                raise ValueError("Loop cluster references an unknown or self node")
        return self
