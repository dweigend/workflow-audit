import unicodedata
from collections import defaultdict, deque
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
        return UserNode.model_validate(
            {"id": node_id, "kind": "user", "label": "User", "evidenceRefs": span.refs}
        )
    if kind in {"llm", "turn", "run"}:
        return LlmNode.model_validate(
            {
                "id": node_id,
                "kind": "llm",
                "label": span.wire.executed_model or "Model",
                "spanId": span.id,
                "evidenceRefs": span.refs,
            }
        )
    if span.tool_name:
        return ToolNode.model_validate(
            {
                "id": node_id,
                "kind": "tool",
                "label": span.tool_name,
                "name": span.tool_name,
                "spanId": span.id,
                "evidenceRefs": span.refs,
            }
        )
    if kind == "skill_load":
        for item in span.wire.evidence:
            if isinstance(item, ArtifactEvidence):
                return SkillLoadNode.model_validate(
                    {
                        "id": node_id,
                        "kind": "skill_load",
                        "label": "Skill load",
                        "artifactId": item.artifact_id,
                        "evidenceRefs": span.refs,
                    }
                )
    for entry in span.wire.evidence:
        if isinstance(entry, (CiEvidence, TargetedProbeEvidence, VerificationEvidence)):
            return VerifyGateNode.model_validate(
                {
                    "id": node_id,
                    "kind": "verify_gate",
                    "label": f"{entry.kind}: {entry.result}",
                    "result": entry.result,
                    "evidenceRefs": span.refs,
                }
            )
    return TriggerNode(id=node_id, kind="trigger", label=kind.replace("_", " "))


@dataclass
class Loop:
    first: int
    last: int
    retries: set[int]


def _loops(spans: list[Span], back_edges: list[BackEdge]) -> list[Loop]:
    # The timeline has a forward edge between consecutive spans. Each back
    # edge makes its inclusive interval strongly connected. Overlap joins SCCs.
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
) -> GraphIR:
    nodes = [_span_node(span) for span in spans]
    deltas = {f"span:{span.id}": delta for span, delta in context_deltas}
    edges = [
        GraphEdge.model_validate(
            {
                "from": a.id,
                "to": b.id,
                "kind": "next",
                **(
                    {"contextDeltaTokens": delta}
                    if (delta := deltas.get(b.id)) is not None
                    else {}
                ),
            }
        )
        for a, b in pairwise(nodes)
    ]
    positions = {span.id: index for index, span in enumerate(spans)}
    for index, span in enumerate(spans):
        parent = span.wire.parent_span_id
        if parent in positions and positions[parent] + 1 < index:
            edges.append(
                GraphEdge.model_validate(
                    {
                        "from": nodes[positions[parent]].id,
                        "to": nodes[index].id,
                        "kind": "supports",
                    }
                )
            )
    for first, last in dict.fromkeys(
        (edge.first.id, edge.last.id) for edge in back_edges
    ):
        edges.append(
            GraphEdge.model_validate(
                {"from": f"span:{last}", "to": f"span:{first}", "kind": "loops_to"}
            )
        )
    for loop in _loops(spans, back_edges):
        members = nodes[loop.first : loop.last + 1]
        cluster = LoopClusterNode.model_validate(
            {
                "id": f"loop:{spans[loop.first].id}",
                "kind": "loop_cluster",
                "label": "Repeated work",
                "iterationCount": len(loop.retries) + 1,
                "memberIds": [node.id for node in members],
            }
        )
        nodes.append(cluster)
        edges.append(
            GraphEdge.model_validate(
                {"from": members[0].id, "to": cluster.id, "kind": "supports"}
            )
        )
    return GraphIR.model_validate({"schemaVersion": 1, "nodes": nodes, "edges": edges})


def _orchestration_graph(
    root: str,
    members: list[str],
    forest: Forest,
    snapshot: Snapshot,
    governance: Governance,
) -> GraphIR:
    root_id = f"thread:{root}"
    nodes: list[GraphNode] = [
        OrchestratorNode.model_validate(
            {
                "id": root_id,
                "kind": "orchestrator",
                "label": "Orchestrator",
                "threadId": root,
            }
        )
    ]
    edges = []
    included = set(members)
    for child in members[1:]:
        delegation = forest.parents[child]
        node = DelegateNode.model_validate(
            {
                "id": f"thread:{child}",
                "kind": "delegate",
                "label": delegation.role or "Delegate",
                "threadId": child,
                "parentThreadId": delegation.parent,
                **({"role": delegation.role} if delegation.role else {}),
            }
        )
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
    return GraphIR.model_validate(
        {
            "schemaVersion": 1,
            "nodes": nodes,
            "edges": [GraphEdge.model_validate(edge) for edge in edges],
        }
    )


def orchestration_tree(
    root: str,
    members: list[str],
    forest: Forest,
    snapshot: Snapshot,
    governance: Governance,
) -> OrchestrationTree:
    return OrchestrationTree.model_validate(
        {
            "schemaVersion": 1,
            "rootThreadId": root,
            "threads": [snapshot.threads[thread_id].summary for thread_id in members],
            "delegations": [
                OrchestrationLink.model_validate(
                    {
                        "parentThreadId": forest.parents[child].parent,
                        "childThreadId": child,
                    }
                )
                for child in members[1:]
            ],
            "graph": _orchestration_graph(root, members, forest, snapshot, governance),
            "reviews": governance.reviews,
            "technicalStops": governance.stops,
        }
    )


def _label(label: str) -> str:
    escaped = ""
    in_whitespace = False
    for char in label[:24]:
        whitespace = unicodedata.category(char) in {"Cc", "Cf"} or char.isspace()
        if whitespace:
            if in_whitespace:
                continue
            char = " "
        in_whitespace = whitespace
        if not (char.isalnum() or char in " .,:!?_+=/-"):
            char = f"#{ord(char)};"
        if len((escaped + char).encode()) > 68:
            break
        escaped += char
    return escaped


def compact_mermaid(graph: GraphIR) -> str:
    """Render the graph within the byte budget, pruning oversized graphs."""
    lines = ["flowchart TD"]
    if not graph.nodes:
        return lines[0]
    # M0 compares IDs as UTF-16 strings.
    nodes = sorted(graph.nodes, key=lambda node: node.id.encode("utf-16-be"))
    ids = {node.id: f"n{i}" for i, node in enumerate(nodes)}
    labels = {node.id: f'{ids[node.id]}["{_label(node.label)}"]' for node in nodes}
    complete = "\n".join(
        [
            *lines,
            *labels.values(),
            *sorted(f"{ids[edge.from_]}-->{ids[edge.to]}" for edge in graph.edges),
        ]
    )
    if len((complete + "\n").encode()) < 300:
        return complete

    adjacency: dict[str, list[tuple[str, str]]] = defaultdict(list)
    links = set()
    for edge in graph.edges:
        link = (edge.from_, edge.to)
        if link not in links:
            links.add(link)
            adjacency[edge.from_].append(link)
            if edge.to != edge.from_:
                adjacency[edge.to].append(link)
    for neighbors in adjacency.values():
        neighbors.sort(key=lambda link: (ids[link[0]], ids[link[1]]))
    start = next((node.id for node in nodes if adjacency[node.id]), nodes[0].id)
    pending = deque([start])
    visited = {start}
    emitted: set[tuple[str, str]] = set()
    lines.append(labels[start])
    # Reserve the newline added by the CLI.
    remaining = 299 - len(("\n".join(lines) + "\n").encode())
    while pending:
        for source, target in adjacency[pending.popleft()]:
            if (source, target) in emitted:
                continue
            new = [
                node for node in dict.fromkeys((source, target)) if node not in visited
            ]
            addition = [
                *(labels[node] for node in new),
                f"{ids[source]}-->{ids[target]}",
            ]
            size = len(("\n" + "\n".join(addition)).encode())
            if size > remaining:
                continue
            remaining -= size
            lines.extend(addition)
            visited.update(new)
            pending.extend(new)
            emitted.add((source, target))
    omission = "%% more omitted"
    if (len(visited) < len(nodes) or len(emitted) < len(links)) and (
        len(("\n" + omission).encode()) <= remaining
    ):
        lines.append(omission)
    return "\n".join(lines)
