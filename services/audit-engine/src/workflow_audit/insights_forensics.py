"""Deterministic, evidence-linked dependency slicing for a single session."""

import json
import sqlite3
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import cast

from .insights_db import (
    LLM_MODEL,
    WRITES,
    Row,
    Scope,
    Session,
    optional,
    prepare_files,
    prepare_signals,
    rows,
    stored_labels,
    thread_label,
)
from .insights_metrics import dashboard_context, prepare_carry

# Ordered priors. An observed symptom cannot, on its own, identify its cause.
CAUSE_MARKERS = {
    "orchestration_tool": {
        "instruction_delivery_gap",
        "delegation_failed",
        "handoff_failed",
        "tool_unavailable",
        "model_routing_mismatch",
    },
    "task": {"task_conflict", "requirement_change", "acceptance_criteria_conflict"},
    "prompt_skill": {"skill_load_failed", "skill_conflict", "instruction_conflict"},
    "model": {"confirmed_model_failure"},
    "model_pair": {"confirmed_model_pair_failure"},
}


@dataclass(slots=True)
class Event:
    span_id: str
    thread_id: str
    at: int
    kind: str
    locator: str | None = None
    tool: str | None = None
    parent: str | None = None
    turn: str | None = None
    tokens: int = 0
    model: str | None = None
    files: list[tuple[str, str]] = field(default_factory=list)

    def ref(self) -> Row:
        return {
            "spanId": self.span_id,
            "threadId": self.thread_id,
            "locator": self.locator,
        }

    def to_wire(self) -> Row:
        return {
            **self.ref(),
            "atMs": self.at,
            "kind": self.kind,
            "tool": self.tool,
            "model": self.model,
            "files": sorted({path for path, _ in self.files}),
        }


@dataclass(slots=True)
class Graph:
    events: dict[str, Event]
    incoming: dict[str, set[tuple[str, str]]] = field(
        default_factory=lambda: defaultdict(set)
    )

    def link(self, source: str | None, target: str, kind: str) -> None:
        if source is not None and source in self.events and source != target:
            self.incoming[target].add((source, kind))

    def backward_slice(
        self, anchor: str, prior: str | None, *, dashboard: bool = False
    ) -> list[Event]:
        pending = deque([anchor])
        visited = {anchor}
        if prior and prior in self.events and prior != anchor:
            pending.append(prior)
            visited.add(prior)
        selected = []
        while pending and len(selected) < 15:
            span = pending.popleft()
            selected.append(self.events[span])
            for predecessor, _ in sorted(
                self.incoming[span],
                key=(lambda edge: chronology(self.events[edge[0]]))
                if dashboard
                else lambda edge: (-self.events[edge[0]].at, edge[0], edge[1]),
                reverse=dashboard,
            ):
                if predecessor not in visited and (
                    not dashboard
                    or chronology(self.events[predecessor])
                    < chronology(self.events[span])
                ):
                    pending.append(predecessor)
                    visited.add(predecessor)
        return sorted(selected, key=chronology)


def chronology(event: Event) -> tuple[int, str]:
    return event.at, event.span_id


def _focus(
    db: sqlite3.Connection, thread_id: str, scope: Scope
) -> tuple[str, list[Row]]:
    candidates = list(
        db.execute(
            """SELECT thread_id,native_session_id,harness FROM inventory
               WHERE thread_id=? OR native_session_id=?
               ORDER BY thread_id=? DESC,active DESC,is_t3 DESC,updated_at_ms DESC,thread_id""",
            (thread_id, thread_id, thread_id),
        )
    )
    if not candidates:
        raise ValueError(f"No telemetry for thread {thread_id!r}")
    exact = candidates[0]
    related = list(
        db.execute(
            """SELECT i.thread_id AS threadId,i.source_id AS sourceId,i.is_t3 AS isT3,
                      i.native_session_id AS nativeSessionId,i.active,
                      c.thread_id IS NOT NULL AS inScope
               FROM inventory i LEFT JOIN cohort c USING(thread_id)
               WHERE i.thread_id=? OR (i.harness=? AND i.native_session_id=?)
               ORDER BY i.thread_id=? DESC,i.is_t3 DESC,i.updated_at_ms DESC,i.thread_id""",
            (exact[0], exact[2], exact[1], exact[0]),
        )
    )
    selected = [row["threadId"] for row in related if row["inScope"]]
    if scope.source != "all":
        selected = selected[:1]
    db.execute(
        "DELETE FROM cohort WHERE thread_id NOT IN (SELECT value FROM json_each(?))",
        (json.dumps(selected),),
    )
    return (selected[0] if selected else exact[0]), [
        {**dict(row), "analyzed": row["threadId"] in selected} for row in related
    ]


def _events(db: sqlite3.Connection, scope: Scope) -> dict[str, Event]:
    tokens = optional(db, "spans", "s.")("result_tokens_est")
    events = {
        row[0]: Event(*row)
        for row in db.execute(
            f"""SELECT s.span_id,s.thread_id,
                      s.started_at_ms+CASE WHEN s.kind IN ('llm','user','run','turn','compaction')
                        THEN 0 ELSE coalesce(s.duration_ms,0) END AS at,s.kind,
                      json_extract(s.span_json,'$.evidence[0].locator'),s.tool_name,s.parent_span_id,
                      json_extract(s.span_json,'$.turnId'),coalesce({tokens},0),{LLM_MODEL}
               FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
                 AND s.started_at_ms BETWEEN :start AND :end
               WHERE s.kind NOT IN ('checkpoint','reasoning','notification')
               ORDER BY at,s.span_id""",
            scope.params(),
        )
    }
    for span, path, op in db.execute(
        "SELECT span_id,rel_path,op FROM file_events ORDER BY span_id,rel_path,op"
    ):
        if span in events:
            events[span].files.append((path, op))
    return events


def _delegations(db: sqlite3.Connection, scope: Scope, graph: Graph) -> None:
    related = db.execute(
        """WITH endpoints AS (
             SELECT d.delegation_id, coalesce(p.native_id,d.parent_thread_id) AS parent,
                    coalesce(a.native_id,d.child_thread_id) AS child,
                    d.started_at_ms,d.completed_at_ms,d.status
             FROM delegation_links d
             LEFT JOIN thread_aliases p ON p.thread_id=d.parent_thread_id
             LEFT JOIN thread_aliases a ON a.thread_id=d.child_thread_id
             WHERE d.started_at_ms BETWEEN :start AND :end
           )
           SELECT d.*,
                   (SELECT s.span_id FROM spans s
                   WHERE s.thread_id=d.parent AND s.kind='delegate'
                     AND s.started_at_ms BETWEEN d.started_at_ms-1000 AND d.started_at_ms+1000
                   ORDER BY s.started_at_ms DESC,s.span_id LIMIT 1) AS call_span,
                  (SELECT s.span_id FROM spans s WHERE s.thread_id=d.child
                     AND s.started_at_ms>=d.started_at_ms ORDER BY s.started_at_ms,s.span_id LIMIT 1)
                    AS child_entry
           FROM endpoints d
           WHERE EXISTS (SELECT 1 FROM cohort c WHERE c.thread_id IN (d.parent,d.child))
           ORDER BY d.started_at_ms,d.delegation_id""",
        scope.params(),
    )
    # Edges use actual delegation records. Attach nearby call spans when available.
    for event_id, parent, child, started, completed, status, call, entry in related:
        if event_id in graph.events:
            continue
        graph.events[event_id] = Event(
            event_id, parent, started, "delegation", f"delegation:{event_id}"
        )
        graph.link(call, event_id, "delegation_edge")
        if entry in graph.events:
            graph.link(event_id, entry, "delegation_edge")
        elif entry is not None:
            # Keep the child endpoint inspectable without loading the child's trace.
            observed = db.execute(
                """SELECT started_at_ms,kind,json_extract(span_json,'$.evidence[0].locator')
                   FROM spans WHERE span_id=? AND started_at_ms<=?""",
                (entry, scope.end_ms),
            ).fetchone()
            if observed is not None:
                graph.events[entry] = Event(entry, child, *observed)
                graph.link(event_id, entry, "delegation_edge")
        if completed is not None and completed <= scope.end_ms and status == "failed":
            failure_id = f"{event_id}:failed"
            graph.events[failure_id] = Event(
                failure_id,
                parent,
                completed,
                "delegation_failed",
                f"delegation:{event_id}",
            )
            graph.link(event_id, failure_id, "delegation_edge")
            if entry in graph.events:
                graph.link(entry, failure_id, "delegation_edge")


def _transfers(db: sqlite3.Connection, scope: Scope, graph: Graph) -> None:
    related = db.execute(
        """WITH endpoints AS (
             SELECT e.event_id,coalesce(s.native_id,e.source_thread_id) AS source,
                    coalesce(t.native_id,e.target_thread_id) AS target,
                    e.kind,e.status,e.occurred_at_ms
             FROM context_events e
             LEFT JOIN thread_aliases s ON s.thread_id=e.source_thread_id
             LEFT JOIN thread_aliases t ON t.thread_id=e.target_thread_id
             WHERE e.occurred_at_ms BETWEEN :start AND :end
           )
           SELECT * FROM endpoints e
           WHERE EXISTS (SELECT 1 FROM cohort WHERE thread_id IN (e.source,e.target))
           ORDER BY occurred_at_ms,event_id""",
        scope.params(),
    )
    turns: dict[str, list[Event]] = defaultdict(list)
    for event in graph.events.values():
        if event.kind == "llm":
            turns[event.thread_id].append(event)
    for span, source, target, kind, status, at in related:
        failed = status in {"failed", "error", "rejected"}
        event_kind = "handoff_failed" if failed else kind
        graph.events[span] = Event(
            span, source, at, event_kind, f"context_event:{span}"
        )
        prior = max(
            (event for event in turns[source] if event.at <= at),
            key=lambda event: (event.at, event.span_id),
            default=None,
        )
        if prior is not None:
            graph.link(prior.span_id, span, "carry_edge")
        if not failed and target:
            next_turn = min(
                (event for event in turns[target] if event.at >= at),
                key=lambda event: (event.at, event.span_id),
                default=None,
            )
            if next_turn is not None:
                graph.link(span, next_turn.span_id, "carry_edge")


def _structure(graph: Graph) -> None:
    per_thread: dict[str, list[Event]] = defaultdict(list)
    for event in graph.events.values():
        per_thread[event.thread_id].append(event)
    for events in per_thread.values():
        last_write: dict[str, str] = {}
        last_read: dict[str, str] = {}
        last_turn: dict[str, str] = {}
        turn_parent = user = previous_llm = compaction = None
        carried = False
        pending_results: list[str] = []
        for event in sorted(events, key=lambda value: (value.at, value.span_id)):
            span = event.span_id
            graph.link(event.parent, span, "parent_edge")
            if event.kind in {"user", "turn", "run"}:
                user = span
                turn_parent = None
            elif event.kind == "llm":
                graph.link(user, span, "turn_edge")
                graph.link(compaction, span, "carry_edge")
                compaction = None
                if carried:
                    graph.link(previous_llm, span, "carry_edge")
                for result in pending_results:
                    graph.link(result, span, "carry_edge")
                carried = carried or bool(pending_results)
                pending_results.clear()
                previous_llm = turn_parent = span
            elif event.kind == "compaction":
                if carried:
                    graph.link(previous_llm, span, "carry_edge")
                for result in pending_results:
                    graph.link(result, span, "carry_edge")
                pending_results.clear()
                carried = False
                compaction = span
                turn_parent = None
            else:
                graph.link(
                    last_turn.get(event.turn) if event.turn else turn_parent,
                    span,
                    "turn_edge",
                )
            if event.tokens and event.kind in {"tool", "tool_substep", "system"}:
                pending_results.append(span)
            if event.turn:
                last_turn[event.turn] = span
            for path, op in event.files:
                graph.link(last_write.get(path), span, "data_flow")
                if op == "read":
                    last_read[path] = span
                else:
                    graph.link(last_read.pop(path, None), span, "data_flow")
                    last_write[path] = span


def _symptoms(
    db: sqlite3.Connection, scope: Scope, graph: Graph, carry_threshold: int
) -> list[Row]:
    signals = rows(
        db,
        f"""SELECT mode,span_id,prior_span_id,at,thread_id,file_span_id FROM signals
            UNION ALL
            SELECT 'reedit_drift',span_id,prior_span_id,at,thread_id,span_id FROM (
              SELECT span_id,at,thread_id,
                     row_number() OVER span_path AS edits,
                     first_value(span_id) OVER span_path AS prior_span_id
              FROM file_events WHERE op IN {WRITES}
              WINDOW span_path AS (PARTITION BY thread_id,rel_path ORDER BY at,span_id)
            ) WHERE edits>=3
            ORDER BY at,span_id,mode""",
        scope,
    )
    for signal in signals:
        anchor, prior = signal["span_id"], signal["prior_span_id"]
        assert isinstance(anchor, str)
        if isinstance(prior, str) and anchor in graph.events:
            kind = {
                "identical_error_retry": "retry_edge",
                "duplicate_fetch": "retry_edge",
                "reedit_drift": "data_flow",
            }.get(str(signal["mode"]), "verification_edge")
            graph.link(prior, anchor, kind)
        file_span = signal["file_span_id"]
        if isinstance(file_span, str) and str(signal["mode"]).endswith("_done"):
            graph.link(file_span, anchor, "verification_edge")
    first_consumer: dict[str, Event] = {}
    for target, sources in graph.incoming.items():
        event = graph.events[target]
        if event.kind == "llm":
            for source, kind in sources:
                previous = first_consumer.get(source)
                if kind == "carry_edge" and (
                    previous is None
                    or (event.at, target) < (previous.at, previous.span_id)
                ):
                    first_consumer[source] = event
    for event in graph.events.values():
        if (
            event.kind in {"tool", "tool_substep", "system"}
            and event.tokens >= carry_threshold
        ) and (consumer := first_consumer.get(event.span_id)):
            signals.append(
                {
                    "mode": "context_carry",
                    "span_id": consumer.span_id,
                    "prior_span_id": event.span_id,
                    "at": consumer.at,
                    "thread_id": event.thread_id,
                }
            )
        if event.kind in set().union(*CAUSE_MARKERS.values()):
            signals.append(
                {
                    "mode": event.kind,
                    "span_id": event.span_id,
                    "prior_span_id": None,
                    "at": event.at,
                    "thread_id": event.thread_id,
                }
            )
    return signals


def _episodes(graph: Graph, symptoms: list[Row], limit: int) -> list[Row]:
    groups: dict[tuple[str, str, str], list[Row]] = defaultdict(list)
    roots: dict[tuple[str, str], str] = {}
    for symptom in sorted(
        symptoms,
        key=lambda row: (int(str(row["at"])), str(row["span_id"]), str(row["mode"])),
    ):
        anchor, mode = str(symptom["span_id"]), str(symptom["mode"])
        if anchor not in graph.events:
            continue
        prior = str(symptom["prior_span_id"] or anchor)
        root = roots.get((mode, prior), prior)
        roots[mode, anchor] = root
        # Coalesce repeated steps that share a dependency within the same mode.
        groups[graph.events[anchor].thread_id, mode, root].append(symptom)
    ranked = sorted(
        groups.items(),
        key=lambda item: (-len(item[1]), -int(str(item[1][-1]["at"])), item[0]),
    )
    output: list[Row] = []
    for (_, mode, root), items in ranked[: min(limit, 5)]:
        anchor = str(items[-1]["span_id"])
        steps = graph.backward_slice(anchor, root)
        cause = "unattributed"
        turning_point = graph.events.get(root, graph.events[anchor])
        for domain, markers in CAUSE_MARKERS.items():
            if marker := next(
                (event for event in steps if event.kind in markers), None
            ):
                cause, turning_point = domain, marker
                break
        symptom = graph.events[anchor]
        root_event = graph.events.get(root, symptom)
        file_span = items[-1].get("file_span_id")
        file_event = graph.events.get(file_span) if isinstance(file_span, str) else None
        representative = (symptom, root_event, turning_point)
        file_events = (*representative, *((file_event,) if file_event else ()))
        primary_file = next(
            (
                path
                for event in file_events
                for path, _ in sorted(
                    event.files, key=lambda item: (item[1] == "read", item[0])
                )
            ),
            None,
        )
        output.append(
            {
                "mode": mode,
                "causeDomain": cause,
                "evidenceLevel": "E2",
                "eventCount": len(items),
                "primaryFile": primary_file,
                "primaryTool": next(
                    (event.tool for event in representative if event.tool), None
                ),
                "primaryTurningPoint": turning_point.ref(),
                "evidenceRefs": [
                    graph.events[span].ref()
                    for span in dict.fromkeys((turning_point.span_id, anchor))
                ],
                "backwardSlice": [event.to_wire() for event in steps],
            }
        )
    return output


def forensics(
    db: sqlite3.Connection,
    scope: Scope,
    thread_id: str,
    carry_threshold: int,
    *,
    include_edges: bool = True,
) -> Row:
    focus, linked = _focus(db, thread_id, scope)
    prepare_files(db, scope)
    prepare_signals(db, scope)
    graph = Graph(_events(db, scope))
    _delegations(db, scope, graph)
    _structure(graph)
    _transfers(db, scope, graph)
    symptoms = _symptoms(db, scope, graph, carry_threshold)
    episodes = _episodes(graph, symptoms, scope.limit)
    visible = set()
    for episode in episodes:
        steps = episode["backwardSlice"]
        assert isinstance(steps, list)
        visible.update(step["spanId"] for step in steps)
    edges = (
        [
            {"fromSpanId": source, "toSpanId": target, "kind": kind}
            for target in sorted(graph.incoming)
            for source, kind in sorted(graph.incoming[target])
            if target in visible and source in visible
        ]
        if include_edges
        else []
    )
    coverage = dict(
        Counter(kind for sources in graph.incoming.values() for _, kind in sources)
    )
    return {
        "threadId": focus,
        "linkedThreads": linked,
        "graphCoverage": [{"events": len(graph.events), **coverage}],
        **({"dependencyEdges": edges} if include_edges else {}),
        "episodes": episodes,
    }


def _dashboard_structure(graph: Graph) -> None:
    previous_write: dict[str, str] = {}
    turn = call = compaction = None
    pending = []
    for event in graph.events.values():
        span = event.span_id
        graph.link(event.parent, span, "parent_edge")
        if event.kind in {"user", "turn", "run"}:
            turn, call = span, None
        elif event.kind in {"llm", "compaction"}:
            if event.kind == "llm":
                graph.link(turn, span, "turn_edge")
                graph.link(compaction, span, "carry_edge")
            graph.link(call, span, "turn_edge")
            for prior in pending:
                graph.link(prior, span, "carry_edge")
            pending.clear()
            call, compaction = (span, None) if event.kind == "llm" else (None, span)
        else:
            graph.link(call or turn, span, "turn_edge")
            if event.tokens and event.tool:
                pending.append(span)
        for path, op in event.files:
            graph.link(previous_write.get(path), span, "data_flow")
            if op in WRITE_OPS:
                previous_write[path] = span


WRITE_OPS = frozenset(("create", "write", "edit", "delete"))
CAUSES = {kind: domain for domain, kinds in CAUSE_MARKERS.items() for kind in kinds}


def _dashboard_episodes(
    db: sqlite3.Connection, graph: Graph, carries: list[Row]
) -> list[Row]:
    events = list(graph.events.values())
    order = {event.span_id: i for i, event in enumerate(events)}
    signals = [
        tuple(row)
        for row in db.execute("""SELECT mode,span_id,prior_span_id FROM signals
                                                   ORDER BY mode DESC,at,span_id""")
        if row["span_id"] in order and row["prior_span_id"] in order
    ]
    first: dict[str, str] = {}
    counts: Counter[str] = Counter()
    for event in events:
        span = event.span_id
        for path in dict.fromkeys(path for path, op in event.files if op in WRITE_OPS):
            counts[path] += 1
            if counts[path] >= 3:
                signals.append(("reedit_drift", span, first[path]))
            first.setdefault(path, span)
        if event.kind in CAUSES:
            signals.append((event.kind, span, span))
    calls = [chronology(event) for event in events if event.kind == "llm"]
    for carry in [
        row
        for row in carries
        if cast(int, row["resultTokensEst"]) >= 1000 and row["remainingLlmTurns"]
    ][:5]:
        index = bisect_right(calls, (cast(int, carry["atMs"]), str(carry["spanId"])))
        if index < len(calls):
            signals.append(("context_carry", calls[index][1], str(carry["spanId"])))
    roots, groups = {}, defaultdict(list)
    for mode, span, prior in sorted(signals, key=lambda item: order[item[1]]):
        root = roots[mode, span] = roots.get((mode, prior), prior)
        groups[mode, root].append((span, prior))
        graph.link(prior, span, "symptom_edge")
    ranked = sorted(
        groups.items(), key=lambda item: (-len(item[1]), -order[item[1][-1][0]])
    )
    return [
        _dashboard_episode(graph, events, order, mode, items[-1][0], items[0][1])
        for (mode, _), items in ranked[:5]
    ]


def _dashboard_episode(
    graph: Graph,
    events: list[Event],
    order: dict[str, int],
    mode: str,
    anchor: str,
    root: str,
) -> Row:
    steps = graph.backward_slice(anchor, root, dashboard=True)
    links = {e.span_id for e in steps}
    cause = next((e for e in steps if e.kind in CAUSES), None)
    for i in range(order[anchor] - 1, -1, -1):
        if len(steps) >= 5:
            break
        if events[i].span_id not in links:
            steps.append(events[i])
    primary = [graph.events[anchor], graph.events[root]]
    if cause:
        primary.append(cause)
    files = sorted(
        (file for event in primary for file in event.files),
        key=lambda file: file[1] == "read",
    )
    refs = lambda e: {"spanId": e.span_id, "threadId": e.thread_id}
    backward = []
    for e in sorted(steps, key=chronology):
        paths = sorted({path for path, _ in e.files})
        backward.append(
            dict(
                **refs(e),
                atMs=e.at,
                kind=e.kind,
                tool=e.tool,
                files=paths[:3],
                moreCount=max(0, len(paths) - 3),
                inDependencySlice=e.span_id in links,
            )
        )
    return {
        "mode": mode,
        "primaryFile": files[0][0] if files else None,
        "primaryTool": next((e.tool for e in primary if e.tool), None),
        "causeDomain": CAUSES[cause.kind] if cause else "unattributed",
        "evidenceLevel": "E2",
        "evidenceRefs": [
            refs(graph.events[span])
            for span in dict.fromkeys(e.span_id for e in primary)
        ],
        "backwardSlice": backward,
    }


def dashboard_forensics(db: sqlite3.Connection, scope: Scope, session: Session) -> Row:
    prepare_files(db, scope)
    prepare_signals(db, scope, verification=False)
    prepare_carry(db, scope, dashboard=True)
    graph = Graph(_events(db, scope))
    _dashboard_structure(graph)
    carries = rows(
        db,
        """SELECT thread_id AS threadId,span_id AS spanId,tool_name AS tool,at AS atMs,
               result_tokens_est AS resultTokensEst,later_turns AS remainingLlmTurns,cost AS carryCostTokens
               FROM carried ORDER BY cost DESC,at DESC,span_id DESC""",
        scope,
    )
    related = [(tid, "session") for tid in session["members"]]
    related.extend(
        db.execute(
            """WITH ids AS (SELECT value FROM json_each(?))
        SELECT parent_thread_id AS threadId,'parent' AS relation FROM delegations WHERE child_thread_id IN ids
        UNION SELECT child_thread_id,'child' FROM delegations WHERE parent_thread_id IN ids
        UNION SELECT parent_thread_id,'parent' FROM threads WHERE thread_id IN ids AND parent_thread_id IS NOT NULL
        UNION SELECT thread_id,'child' FROM threads WHERE parent_thread_id IN ids LIMIT 30""",
            (json.dumps(session["members"]),),
        )
    )
    labels = stored_labels(db, {tid for tid, _ in related})
    seen = {session["threadId"]}
    linked = []
    for tid, relation in related:
        if tid not in seen and tid in labels:
            linked.append({**labels[tid], "relation": relation})
        seen.add(tid)
    return dict(
        **thread_label(session),
        context=dashboard_context(db, scope, session),
        linkedThreads=linked,
        topCarryCostSpans=[row for row in carries if row["tool"] is not None][:5],
        episodes=_dashboard_episodes(db, graph, carries),
    )
