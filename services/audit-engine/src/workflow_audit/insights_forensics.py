"""Deterministic, evidence-linked dependency slicing for a single session."""

import json
import sqlite3
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from itertools import islice
from operator import attrgetter
from typing import NamedTuple, cast

from .insights_db import (
    Row,
    Scope,
    Session,
    optional,
    prepare_files,
    repeat_signals,
    rows,
    stored_labels,
    thread_label,
)
from .insights_metrics import dashboard_context, prepare_carry

# Only explicit markers can identify a cause domain.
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
    tool: str | None = None
    parent: str | None = None
    tokens: int = 0
    files: list[tuple[str, str]] = field(default_factory=list)

    def ref(self) -> Row:
        return {"spanId": self.span_id, "threadId": self.thread_id}

    def to_wire(self, dependency: bool) -> Row:
        files = sorted({path for path, _ in self.files})
        return dict(
            **self.ref(),
            atMs=self.at,
            kind=self.kind,
            tool=self.tool,
            files=files[:3],
            moreCount=max(0, len(files) - 3),
            inDependencySlice=dependency,
        )


@dataclass(slots=True)
class Graph:
    events: dict[str, Event]
    incoming: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def link(self, source: str | None, target: str) -> None:
        if source is not None and source in self.events and source != target:
            self.incoming[target].add(source)

    def backward_slice(self, anchor: str, prior: str) -> list[Event]:
        pending = deque([anchor])
        visited = {anchor}
        if prior in self.events and prior != anchor:
            pending.append(prior)
            visited.add(prior)
        selected = []
        while pending and len(selected) < 15:
            span = pending.popleft()
            selected.append(self.events[span])
            for predecessor in sorted(
                self.incoming[span],
                key=lambda sid: chronology(self.events[sid]),
                reverse=True,
            ):
                if predecessor not in visited and chronology(
                    self.events[predecessor]
                ) < chronology(self.events[span]):
                    pending.append(predecessor)
                    visited.add(predecessor)
        return sorted(selected, key=chronology)


def chronology(event: Event) -> tuple[int, str]:
    return event.at, event.span_id


def _events(db: sqlite3.Connection, scope: Scope) -> dict[str, Event]:
    tokens = optional(db, "spans", "s.")("result_tokens_est")
    events = {
        row[0]: Event(*row)
        for row in db.execute(
            f"""SELECT s.span_id,s.thread_id,
                      s.started_at_ms+CASE WHEN s.kind IN ('llm','user','run','turn','compaction')
                        THEN 0 ELSE coalesce(s.duration_ms,0) END AS at,s.kind,
                      s.tool_name,s.parent_span_id,coalesce({tokens},0)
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


WRITE_OPS = frozenset(("create", "write", "edit", "delete"))
CAUSES = {kind: domain for domain, kinds in CAUSE_MARKERS.items() for kind in kinds}


def _structure(graph: Graph) -> None:
    threads: dict[str, list[Event]] = defaultdict(list)
    for event in graph.events.values():
        threads[event.thread_id].append(event)
    for events in threads.values():
        writes: dict[str, str] = {}
        user = call = compaction = None
        pending: list[str] = []
        for event in events:
            span, kind = event.span_id, event.kind
            graph.link(event.parent, span)
            if kind in {"user", "turn", "run"}:
                user, call = span, None
            elif kind in {"llm", "compaction"}:
                graph.link(call, span)
                for prior in pending:
                    graph.link(prior, span)
                if kind == "llm":
                    graph.link(user, span)
                    graph.link(compaction, span)
                    call, compaction = span, None
                else:
                    call, compaction = None, span
                pending.clear()
            else:
                graph.link(call or user, span)
                if event.tokens and event.tool:
                    pending.append(span)
            for path, op in event.files:
                graph.link(writes.get(path), span)
                if op in WRITE_OPS:
                    writes[path] = span


class Symptom(NamedTuple):
    mode: str
    span: str
    prior: str
    order: int


def _episodes(graph: Graph, symptoms: list[Symptom]) -> list[Row]:
    events = list(graph.events.values())
    groups: dict[tuple[str, str, str], list[Symptom]] = defaultdict(list)
    roots: dict[tuple[str, str], str] = {}
    for symptom in sorted(symptoms, key=attrgetter("order")):
        mode, anchor, prior, _ = symptom
        root = roots[mode, anchor] = roots.get((mode, prior), prior)
        groups[graph.events[anchor].thread_id, mode, root].append(symptom)
        graph.link(prior, anchor)
    ranked = sorted(groups.values(), key=lambda items: (-len(items), -items[-1].order))
    output: list[Row] = []
    for items in ranked[:5]:
        last = items[-1]
        steps = graph.backward_slice(last.span, items[0].prior)
        symptom = graph.events[last.span]
        dependency = graph.events[items[0].prior]
        marker = next((event for event in steps if event.kind in CAUSES), None)
        primary = [symptom, dependency]
        if marker is not None:
            primary.append(marker)
        files = sorted(
            (file for event in primary for file in event.files),
            key=lambda file: file[1] == "read",
        )
        links = {event.span_id for event in steps}
        nearby = (
            event
            for event in reversed(events[: last.order])
            if event.span_id not in links
        )
        steps.extend(islice(nearby, max(0, 5 - len(steps))))
        output.append(
            {
                "mode": last.mode,
                "causeDomain": CAUSES[marker.kind] if marker else "unattributed",
                "evidenceLevel": "E2",
                "primaryFile": files[0][0] if files else None,
                "primaryTool": next(
                    (event.tool for event in primary if event.tool), None
                ),
                "evidenceRefs": list(
                    {event.span_id: event.ref() for event in primary}.values()
                ),
                "backwardSlice": [
                    event.to_wire(event.span_id in links)
                    for event in sorted(steps, key=chronology)
                ],
            }
        )
    return output


def _dashboard_symptoms(
    repeats: list[tuple[str, str, str]], graph: Graph, carries: list[Row]
) -> list[Symptom]:
    events = list(graph.events.values())
    order = {event.span_id: i for i, event in enumerate(events)}
    signals = [
        (mode, span, prior)
        for mode, span, prior in repeats
        if span in order and prior in order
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
    return [Symptom(mode, span, prior, order[span]) for mode, span, prior in signals]


def dashboard_forensics(db: sqlite3.Connection, scope: Scope, session: Session) -> Row:
    prepare_files(db, scope)
    repeats = repeat_signals(db, scope)
    prepare_carry(db, scope)
    graph = Graph(_events(db, scope))
    _structure(graph)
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
        episodes=_episodes(graph, _dashboard_symptoms(repeats, graph, carries)),
    )
