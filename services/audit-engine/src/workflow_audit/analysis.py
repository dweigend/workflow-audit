from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil

from workflow_audit_contracts import GraphIR, OrchestrationTree

from .behavior import friction, inspect_thread, turn_context_deltas
from .config import Settings
from .corrections import inspect_corrections
from .governance import inspect_reviews
from .graphs import execution_graph, orchestration_tree
from .telemetry import Signal, Snapshot
from .topology import build_forest, inspect_topology

type Graph = GraphIR | OrchestrationTree


@dataclass(frozen=True)
class Score:
    thread_id: str
    harness: str
    total_tokens: int
    cache_read_tokens: int
    waste_tokens: int
    waste_ratio: float
    outlier_score: float
    loop_count: int
    finding_count: int

    def to_wire(self) -> dict[str, object]:
        return {
            "threadId": self.thread_id,
            "harness": self.harness,
            "totalTokens": self.total_tokens,
            "cacheReadTokens": self.cache_read_tokens,
            "wasteTokensEst": self.waste_tokens,
            "wasteRatio": self.waste_ratio,
            "outlierScore": self.outlier_score,
            "loopCount": self.loop_count,
            "findingCount": self.finding_count,
        }


@dataclass(frozen=True)
class Analysis:
    graphs: dict[str, list[Graph]]
    signals: list[Signal]
    scores: list[Score]
    outlier_ids: list[str]


def _scores(
    snapshot: Snapshot,
    graphs: dict[str, list[Graph]],
    signals: list[Signal],
) -> list[Score]:
    counts: Counter[str] = Counter()
    risk: Counter[str] = Counter()
    estimate: Counter[str] = Counter()
    for signal in signals:
        counts[signal.thread_id] += 1
        risk[signal.thread_id] += {"info": 0, "warning": 1, "error": 2}[signal.severity]
        estimate[signal.thread_id] += signal.waste_tokens
    result = []
    for thread_id, thread in snapshot.threads.items():
        if thread_id not in snapshot.active_ids:
            continue
        spans = snapshot.spans.get(thread_id, [])
        cache_read = sum((span.cache_read_tokens or 0) for span in spans)
        total = sum(span.prompt_tokens() + (span.output_tokens or 0) for span in spans)
        waste = min(total, estimate[thread_id])
        ratio = waste / total if total else 0.0
        loops = sum(
            node.kind == "loop_cluster"
            for graph in graphs[thread_id]
            if isinstance(graph, GraphIR)
            for node in graph.nodes
        )
        result.append(
            Score(
                thread_id,
                thread.summary.harness,
                total,
                cache_read,
                waste,
                ratio,
                ratio + 0.1 * (risk[thread_id] + loops),
                loops,
                counts[thread_id],
            )
        )
    return sorted(
        result,
        key=lambda score: (-score.outlier_score, -score.waste_tokens, score.thread_id),
    )


def analyze(
    snapshot: Snapshot, settings: Settings, start_ms: int, end_ms: int
) -> Analysis:
    forest = build_forest(snapshot)
    signals = list(friction(snapshot))
    signals.extend(inspect_topology(snapshot, forest, settings, start_ms, end_ms))
    graphs: dict[str, list[Graph]] = defaultdict(list)
    transfer_sources = {event.source for event in snapshot.transfers}
    for thread_id in snapshot.threads:
        if thread_id in snapshot.active_ids:
            spans = snapshot.spans.get(thread_id, [])
            context_deltas = list(turn_context_deltas(spans))
            findings, back_edges = inspect_thread(
                spans,
                context_deltas,
                settings.overlay.rules,
            )
            signals.extend(findings)
            graphs[thread_id].append(execution_graph(spans, back_edges, context_deltas))
        if thread_id in forest.parents:
            continue
        members = forest.members(thread_id)
        spans = sorted(
            (span for member in members for span in snapshot.spans.get(member, [])),
            key=lambda span: (span.wire.started_at_ms, span.id),
        )
        governance = inspect_reviews(thread_id, spans, settings)
        signals.extend(governance.signals)
        signals.extend(
            inspect_corrections(thread_id, spans, snapshot, forest, settings, end_ms)
        )
        if (
            len(members) > 1
            or thread_id in transfer_sources
            or governance.reviews
            or governance.seats
            or governance.interviews
            or governance.stops
        ):
            graphs[thread_id].append(
                orchestration_tree(
                    thread_id,
                    members,
                    forest,
                    snapshot,
                    governance,
                )
            )
    scores = _scores(snapshot, graphs, signals)
    size = ceil(len(scores) * settings.overlay.rules.outlier_fraction)
    outliers = [score.thread_id for score in scores[:size] if score.outlier_score > 0]
    return Analysis(dict(graphs), signals, scores, outliers)
