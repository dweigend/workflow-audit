import unicodedata
from dataclasses import dataclass
from itertools import pairwise

from workflow_audit_contracts import (
    ArtifactEvidence,
    CiEvidence,
    ContextTransferNode,
    DelegateNode,
    GraphEdge,
    GraphIR,
    GraphNode,
    HandoffNode,
    LlmNode,
    LoopClusterNode,
    OrchestrationLink,
    OrchestrationTree,
    OrchestratorNode,
    SkillLoadNode,
    TargetedProbeEvidence,
    ToolNode,
    TriggerNode,
    UserNode,
    VerificationEvidence,
    VerifyGateNode,
)

from .behavior import BackEdge
from .governance import Governance
from .telemetry import Snapshot, Span, ref
from .topology import Forest


def _span_node(span: Span) -> GraphNode:
    node_id = f"span:{span.id}"
    kind = span.wire.kind
    if kind == "user":
        return UserNode.model_construct(
            id=node_id, kind="user", label="User", evidence_refs=span.refs
        )
    if kind in {"llm", "turn", "run"}:
        return LlmNode.model_construct(
            id=node_id,
            kind="llm",
            label=span.wire.executed_model or "Model",
            span_id=span.id,
            evidence_refs=span.refs,
        )
    if span.tool_name:
        return ToolNode.model_construct(
            id=node_id,
            kind="tool",
            label=span.tool_name,
            name=span.tool_name,
            span_id=span.id,
            evidence_refs=span.refs,
        )
    if kind == "skill_load":
        for item in span.wire.evidence:
            if isinstance(item, ArtifactEvidence):
                return SkillLoadNode.model_construct(
                    id=node_id,
                    kind="skill_load",
                    label="Skill load",
                    artifact_id=item.artifact_id,
                    evidence_refs=span.refs,
                )
    for entry in span.wire.evidence:
        if isinstance(entry, (CiEvidence, TargetedProbeEvidence, VerificationEvidence)):
            return VerifyGateNode.model_construct(
                id=node_id,
                kind="verify_gate",
                label=f"{entry.kind}: {entry.result}",
                result=entry.result,
                evidence_refs=span.refs,
            )
    return TriggerNode.model_construct(
        id=node_id, kind="trigger", label=kind.replace("_", " ")
    )


@dataclass
class Loop:
    first: int
    last: int
    retries: set[int]


@dataclass(frozen=True)
class ExecutionGraph:
    spans: list[Span]
    back_edges: list[BackEdge]
    context_deltas: list[tuple[Span, int | None]]
    loops: list[Loop]

    def to_graph(self) -> GraphIR:
        return _execution_graph(self)


def _loops(spans: list[Span], back_edges: list[BackEdge]) -> list[Loop]:
    # The timeline has a forward edge between consecutive spans. Each back
    # edge makes its inclusive interval strongly connected. Overlap joins SCCs.
    if not back_edges:
        return []
    index = {span.id: position for position, span in enumerate(spans)}
    intervals = sorted(
        {(index[edge.first.id], index[edge.last.id]) for edge in back_edges}
    )
    loops: list[Loop] = []
    for first, last in intervals:
        if loops and first <= loops[-1].last:
            loops[-1].last = max(loops[-1].last, last)
            loops[-1].retries.add(last)
        else:
            loops.append(Loop(first, last, {last}))
    return loops


def execution_graph(
    spans: list[Span],
    back_edges: list[BackEdge],
    context_deltas: list[tuple[Span, int | None]],
) -> ExecutionGraph:
    # Keep only the inputs until the graph is exported so a seven-day run
    # need not hold every graph node and edge in memory at once.
    return ExecutionGraph(spans, back_edges, context_deltas, _loops(spans, back_edges))


def _execution_graph(graph: ExecutionGraph) -> GraphIR:
    # Span IDs are unique in SQLite. All links use those IDs, and loop
    # clusters have a distinct prefix and refer only to their member spans.
    spans = graph.spans
    nodes = [_span_node(span) for span in spans]
    deltas = {f"span:{span.id}": delta for span, delta in graph.context_deltas}
    edges = []
    for a, b in pairwise(nodes):
        delta = deltas.get(b.id)
        if delta is None:
            edge = GraphEdge.model_construct(from_=a.id, to=b.id, kind="next")
        else:
            edge = GraphEdge.model_validate(
                {"from": a.id, "to": b.id, "kind": "next", "contextDeltaTokens": delta}
            )
        edges.append(edge)
    positions = {span.id: index for index, span in enumerate(spans)}
    for index, span in enumerate(spans):
        parent = span.wire.parent_span_id
        if parent in positions and positions[parent] + 1 < index:
            edges.append(
                GraphEdge.model_construct(
                    from_=nodes[positions[parent]].id,
                    to=nodes[index].id,
                    kind="supports",
                )
            )
    for first, last in dict.fromkeys(
        (edge.first.id, edge.last.id) for edge in graph.back_edges
    ):
        edges.append(
            GraphEdge.model_construct(
                from_=f"span:{last}", to=f"span:{first}", kind="loops_to"
            )
        )
    for loop in graph.loops:
        members = nodes[loop.first : loop.last + 1]
        cluster = LoopClusterNode.model_construct(
            id=f"loop:{spans[loop.first].id}",
            kind="loop_cluster",
            label="Repeated work",
            iteration_count=len(loop.retries) + 1,
            member_ids=[node.id for node in members],
        )
        nodes.append(cluster)
        edges.append(
            GraphEdge.model_construct(
                from_=members[0].id, to=cluster.id, kind="supports"
            )
        )
    return GraphIR.model_construct(schema_version=1, nodes=nodes, edges=edges)


def _orchestration_graph(
    root: str,
    members: list[str],
    forest: Forest,
    snapshot: Snapshot,
    governance: Governance,
) -> GraphIR:
    root_id = f"thread:{root}"
    nodes: list[GraphNode] = [
        OrchestratorNode.model_construct(
            id=root_id, kind="orchestrator", label="Orchestrator", thread_id=root
        )
    ]
    edges = []
    included = set(members)
    for child in members[1:]:
        delegation = forest.parents[child]
        node = DelegateNode.model_construct(
            id=f"thread:{child}",
            kind="delegate",
            label=delegation.role or "Delegate",
            thread_id=child,
            parent_thread_id=delegation.parent,
        )
        if delegation.role:
            node.role = delegation.role
        nodes.append(node)
        edges.append(
            {"from": f"thread:{delegation.parent}", "to": node.id, "kind": "delegates"}
        )
    for event in snapshot.transfers:
        if event.source not in included or not event.target:
            continue
        fields = {
            "id": f"event:transfer:{event.id}",
            "fromThreadId": event.source,
            "toThreadId": event.target,
            "evidenceRefs": [ref(event.source, event.id)],
        }
        if event.kind == "context_handoff":
            transfer = HandoffNode.model_validate(
                {**fields, "kind": "handoff", "label": "Handoff"}
            )
            kind = "hands_off"
        else:
            transfer = ContextTransferNode.model_validate(
                {
                    **fields,
                    "kind": "context_transfer",
                    "label": "Context transfer",
                    **(
                        {"contextDeltaTokens": event.delta}
                        if event.delta is not None
                        else {}
                    ),
                }
            )
            kind = "transfers_context"
        nodes.append(transfer)
        edges.append(
            {
                "from": f"thread:{event.source}",
                "to": transfer.id,
                "kind": kind,
                **(
                    {"contextDeltaTokens": event.delta}
                    if event.delta is not None
                    else {}
                ),
            }
        )
        if event.target in included:
            edges.append(
                {"from": transfer.id, "to": f"thread:{event.target}", "kind": kind}
            )
    for seat in governance.seats:
        nodes.append(seat)
        edges.append(
            {"from": f"thread:{seat.thread_id}", "to": seat.id, "kind": "reviews"}
        )
    for interview in governance.interviews:
        nodes.append(interview)
        edges.append(
            {
                "from": f"thread:{interview.thread_id}",
                "to": interview.id,
                "kind": "supports",
            }
        )
    return GraphIR.model_construct(
        schema_version=1,
        nodes=nodes,
        edges=[
            GraphEdge.model_validate(edge)
            if "contextDeltaTokens" in edge
            else GraphEdge.model_construct(
                from_=edge["from"], to=edge["to"], kind=edge["kind"]
            )
            for edge in edges
        ],
    )


def orchestration_tree(
    root: str,
    members: list[str],
    forest: Forest,
    snapshot: Snapshot,
    governance: Governance,
) -> OrchestrationTree:
    # Membership and links come from the same rooted forest. Review records
    # are already validated by the governance analysis.
    return OrchestrationTree.model_construct(
        schema_version=1,
        root_thread_id=root,
        threads=[snapshot.threads[thread_id].summary for thread_id in members],
        delegations=[
            OrchestrationLink.model_construct(
                parent_thread_id=forest.parents[child].parent, child_thread_id=child
            )
            for child in members[1:]
        ],
        graph=_orchestration_graph(root, members, forest, snapshot, governance),
        reviews=governance.reviews,
        technical_stops=governance.stops,
    )


# Match the compact rendering contract in M0's mermaid.ts.
COMPACT_MERMAID_MAX_BYTES = 299
_HEADER = "flowchart TD"
_OMITTED = 'more["Additional graph data omitted"]'


def _label(label: str) -> str:
    escaped = ""
    in_whitespace = False
    for char in label[:24]:
        category = unicodedata.category(char)
        whitespace = category in {"Cc", "Cf", "Zs", "Zl", "Zp"}
        if whitespace and in_whitespace:
            continue
        in_whitespace = whitespace
        if whitespace:
            char = " "
        elif category[0] not in "LN" and char not in ".,:!?_+=/-":
            char = f"#{ord(char)};"
        if len((escaped + char).encode()) > 80:
            break
        escaped += char
    return escaped


def _compact_lines(
    declarations: dict[str, str], edges: list[tuple[str, str, str]]
) -> str:
    lines = [_HEADER]
    remaining = COMPACT_MERMAID_MAX_BYTES - len(f"{_HEADER}\n{_OMITTED}".encode())

    def append(chunk: list[str]) -> bool:
        nonlocal remaining
        size = len(("\n" + "\n".join(chunk)).encode())
        if size > remaining:
            return False
        lines.extend(chunk)
        remaining -= size
        return True

    declared: set[str] = set()
    emitted: set[int] = set()
    while True:
        for index, (line, source, target) in enumerate(edges):
            if index in emitted or (
                declared and source not in declared and target not in declared
            ):
                continue
            chunk = [
                declarations[node]
                for node in dict.fromkeys((source, target))
                if node not in declared
            ]
            if append([*chunk, line]):
                declared.update((source, target))
                emitted.add(index)
                break
        else:
            break
    if not emitted:
        for line in declarations.values():
            if not append([line]):
                break
    return "\n".join([*lines, _OMITTED])


def compact_mermaid(graph: GraphIR) -> str:
    """Render the graph within the byte budget, pruning oversized graphs."""
    # M0 compares IDs as UTF-16 strings.
    nodes = sorted(
        graph.nodes, key=lambda node: node.id.encode("utf-16-be", "surrogatepass")
    )
    ids = {node.id: f"n{i}" for i, node in enumerate(nodes)}
    if len(ids) != len(nodes):
        raise TypeError("Duplicate graph node")
    declarations = {
        node.id: f'{ids[node.id]}["{_label(node.label)}"]' for node in nodes
    }
    try:
        # Sort by the rendered line. Equal edges retain their input order.
        edges = sorted(
            (
                (f"{ids[edge.from_]}-->{ids[edge.to]}", edge.from_, edge.to)
                for edge in graph.edges
            ),
            key=lambda edge: edge[0],
        )
    except KeyError as error:
        raise TypeError("Graph edge references an unknown node") from error
    complete = "\n".join(
        [_HEADER, *declarations.values(), *(line for line, _, _ in edges)]
    )
    if len(complete.encode()) <= COMPACT_MERMAID_MAX_BYTES:
        return complete
    return _compact_lines(declarations, edges)
