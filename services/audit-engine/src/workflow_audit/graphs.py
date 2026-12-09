import unicodedata
from dataclasses import dataclass
from itertools import pairwise

from pydantic import BaseModel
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
from .telemetry import Snapshot, Span, Transfer, ref
from .topology import Forest


def _node[T: BaseModel](
    model: type[T], source: str | Span, kind: str, label: str, **fields: object
) -> T:
    if isinstance(source, Span):
        fields.update(id=f"span:{source.id}", evidence_refs=source.refs)
    else:
        fields["id"] = source
    return model.model_construct(_fields_set=None, kind=kind, label=label, **fields)


def _edge(source: str, target: str, kind: str, delta: int | None = None) -> GraphEdge:
    if delta is None:
        return GraphEdge.model_construct(from_=source, to=target, kind=kind)
    return GraphEdge.model_validate(
        {"from": source, "to": target, "kind": kind, "contextDeltaTokens": delta}
    )


def _span_node(span: Span) -> GraphNode:
    kind = span.wire.kind
    if kind == "user":
        return _node(UserNode, span, "user", "User")
    if kind in {"llm", "turn", "run"}:
        return _node(
            LlmNode, span, "llm", span.wire.executed_model or "Model", span_id=span.id
        )
    if tool := span.tool_name:
        return _node(ToolNode, span, "tool", tool, name=tool, span_id=span.id)
    if kind == "skill_load":
        for item in span.wire.evidence:
            if isinstance(item, ArtifactEvidence):
                return _node(
                    SkillLoadNode,
                    span,
                    "skill_load",
                    "Skill load",
                    artifact_id=item.artifact_id,
                )
    for item in span.wire.evidence:
        if isinstance(item, (CiEvidence, TargetedProbeEvidence, VerificationEvidence)):
            return _node(
                VerifyGateNode,
                span,
                "verify_gate",
                f"{item.kind}: {item.result}",
                result=item.result,
            )
    return _node(TriggerNode, f"span:{span.id}", "trigger", kind.replace("_", " "))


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
    edges = [_edge(a.id, b.id, "next", deltas.get(b.id)) for a, b in pairwise(nodes)]
    positions = {span.id: index for index, span in enumerate(spans)}
    for index, span in enumerate(spans):
        parent = span.wire.parent_span_id
        if parent in positions and positions[parent] + 1 < index:
            edges.append(
                _edge(nodes[positions[parent]].id, nodes[index].id, "supports")
            )
    for first, last in dict.fromkeys(
        (edge.first.id, edge.last.id) for edge in graph.back_edges
    ):
        edges.append(_edge(f"span:{last}", f"span:{first}", "loops_to"))
    for loop in graph.loops:
        members = nodes[loop.first : loop.last + 1]
        cluster = _node(
            LoopClusterNode,
            f"loop:{spans[loop.first].id}",
            "loop_cluster",
            "Repeated work",
            iteration_count=len(loop.retries) + 1,
            member_ids=[node.id for node in members],
        )
        nodes.append(cluster)
        edges.append(_edge(members[0].id, cluster.id, "supports"))
    return GraphIR.model_construct(schema_version=1, nodes=nodes, edges=edges)


def _transfer_node(
    event: Transfer, target: str
) -> tuple[HandoffNode | ContextTransferNode, str]:
    fields: dict[str, object] = {
        "id": f"event:transfer:{event.id}",
        "fromThreadId": event.source,
        "toThreadId": target,
        "evidenceRefs": [ref(event.source, event.id)],
    }
    if event.kind == "context_handoff":
        return HandoffNode.model_validate(
            {**fields, "kind": "handoff", "label": "Handoff"}
        ), "hands_off"
    if event.delta is not None:
        fields["contextDeltaTokens"] = event.delta
    node = ContextTransferNode.model_validate(
        {**fields, "kind": "context_transfer", "label": "Context transfer"}
    )
    return node, "transfers_context"


def orchestration_tree(
    root: str,
    members: list[str],
    forest: Forest,
    snapshot: Snapshot,
    governance: Governance,
) -> OrchestrationTree:
    # Membership and links come from the same rooted forest.
    nodes: list[GraphNode] = [
        _node(
            OrchestratorNode,
            f"thread:{root}",
            "orchestrator",
            "Orchestrator",
            thread_id=root,
        )
    ]
    edges: list[GraphEdge] = []
    included = set(members)
    links: list[OrchestrationLink] = []
    for child in members[1:]:
        delegation = forest.parents[child]
        links.append(
            OrchestrationLink.model_construct(
                parent_thread_id=delegation.parent,
                child_thread_id=child,
            )
        )
        delegate = _node(
            DelegateNode,
            f"thread:{child}",
            "delegate",
            delegation.role or "Delegate",
            thread_id=child,
            parent_thread_id=delegation.parent,
        )
        if delegation.role:
            delegate.role = delegation.role
        nodes.append(delegate)
        edges.append(_edge(f"thread:{delegation.parent}", delegate.id, "delegates"))
    for event in snapshot.transfers:
        if event.source not in included or not event.target:
            continue
        transfer, kind = _transfer_node(event, event.target)
        nodes.append(transfer)
        edges.append(_edge(f"thread:{event.source}", transfer.id, kind, event.delta))
        if event.target in included:
            edges.append(_edge(transfer.id, f"thread:{event.target}", kind))
    for node in governance.seats:
        nodes.append(node)
        edges.append(_edge(f"thread:{node.thread_id}", node.id, "reviews"))
    for node in governance.interviews:
        nodes.append(node)
        edges.append(_edge(f"thread:{node.thread_id}", node.id, "supports"))
    graph = GraphIR.model_construct(schema_version=1, nodes=nodes, edges=edges)
    return OrchestrationTree.model_construct(
        schema_version=1,
        root_thread_id=root,
        threads=[snapshot.threads[thread_id].summary for thread_id in members],
        delegations=links,
        graph=graph,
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
