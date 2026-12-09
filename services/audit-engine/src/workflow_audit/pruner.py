import sqlite3
from dataclasses import dataclass

from .graphs import COMPACT_MERMAID_MAX_BYTES
from .queries import CompletedRun, _select_rows, findings
from .store import encode


@dataclass(frozen=True)
class EvidencePacket:
    thread_id: str
    harness: str
    text: str
    evidence_ids: frozenset[str]

    @property
    def estimated_tokens(self) -> int:
        return (len(self.text.encode("utf-8")) + 3) // 4


def _excerpt(value: str, limit: int) -> str:
    return " ".join(value[:limit].split())


def prune(
    audit: sqlite3.Connection,
    ingest: sqlite3.Connection,
    run: CompletedRun,
    thread_id: str,
    max_chars: int,
) -> EvidencePacket:
    row = ingest.execute(
        """SELECT harness, started_at_ms, ended_at_ms FROM threads WHERE thread_id = ?""",
        (thread_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"No ingest telemetry for thread {thread_id!r}")
    harness, started_ms, ended_ms = row
    score = _select_rows(
        audit,
        """SELECT total_tokens AS totalTokens, waste_tokens_est AS wasteTokensEst,
                  loop_count AS loopCount FROM thread_scores WHERE run_id = ? AND thread_id = ?""",
        run.id,
        thread_id,
    ).fetchone()
    start, end = (run.start_ms, run.end_ms) if score else (None, None)
    span_filter = "thread_id = ? AND (? IS NULL OR started_at_ms BETWEEN ? AND ?)"
    params = (thread_id, start, start, end)
    metrics = _select_rows(
        ingest,
        f"""SELECT count(*) AS spanCount, count(error_hash) AS errorSpanCount,
                   count(DISTINCT error_hash) AS distinctErrorSignatures,
                   coalesce(sum(input_tokens), 0) AS input,
                   coalesce(sum(output_tokens), 0) AS output,
                   coalesce(sum(cache_read_tokens), 0) AS cacheRead,
                   coalesce(sum(cache_write_tokens), 0) AS cacheWrite,
                   max(context_total_tokens) AS peakContext
            FROM spans WHERE {span_filter}""",
        *params,
    ).fetchone()
    packet: dict[str, object] = {
        "threadId": thread_id,
        "harness": harness,
        "startedAtMs": started_ms,
        "endedAtMs": ended_ms,
        "spanCount": metrics["spanCount"],
        "errorSpanCount": metrics["errorSpanCount"],
    }
    text = encode(packet)
    if len(text) > max_chars:
        raise ValueError("Increase max_pruned_chars to fit the thread identity")

    def fit(section: str, value: object) -> bool:
        nonlocal text
        candidate = encode({**packet, section: value})
        if len(candidate) > max_chars:
            return False
        packet[section] = value
        text = candidate
        return True

    evidence_ids = {thread_id}

    def fit_highlight(
        section: str,
        accepted: list[dict[str, object]],
        entry: dict[str, object],
        refs: list[str],
    ) -> None:
        if fit(section, [*accepted, entry]):
            accepted.append(entry)
            evidence_ids.update(refs)

    if score:
        fit("auditWindow", {"startMs": start, "endMs": end})
        fit("auditScore", dict(score))
    if metrics["errorSpanCount"]:
        fit("distinctErrorSignatures", metrics["distinctErrorSignatures"])
    columns = ("input", "output", "cacheRead", "cacheWrite", "peakContext")
    fit("tokenColumns", {name: metrics[name] for name in columns})
    graph = audit.execute(
        """SELECT substr(mermaid_compact, 1, ?) FROM graphs
           WHERE run_id = ? AND thread_id = ?
           ORDER BY CASE kind WHEN 'orchestration_tree' THEN 0 ELSE 1 END, graph_id
           LIMIT 1""",
        (COMPACT_MERMAID_MAX_BYTES, run.id, thread_id),
    ).fetchone()
    if graph:
        fit("mermaid", graph[0])

    highlights: list[dict[str, object]] = []
    for row in findings(audit, run.id, thread_id=thread_id, tier=0, limit=16):
        wire = row["finding"]
        assert isinstance(wire, dict)
        refs = [
            ref["evidenceId"]
            for ref in wire["evidenceRefs"][:8]
            if ref["threadId"] == thread_id
        ]
        span_ids = []
        if refs:
            marks = ", ".join("?" for _ in refs)
            span_ids = [
                span_id
                for (span_id,) in ingest.execute(
                    f"""SELECT span_id FROM spans WHERE {span_filter}
                        AND span_id IN ({marks}) ORDER BY span_id""",
                    (*params, *refs),
                )
            ]
        highlight = {
            "ruleId": wire["ruleId"],
            "severity": wire["severity"],
            "message": _excerpt(wire["message"], 300),
            "spanIds": span_ids,
        }
        fit_highlight("deterministicFindings", highlights, highlight, span_ids)

    samples: list[dict[str, object]] = []
    sampled: set[str] = set()
    for selection, order in (
        ("AND error_hash IS NOT NULL", "started_at_ms DESC"),
        ("AND context_total_tokens IS NOT NULL", "context_total_tokens DESC"),
        ("", "started_at_ms DESC"),
    ):
        rows = _select_rows(
            ingest,
            f"""SELECT span_id AS spanId, kind, substr(tool_name, 1, 80) AS tool,
                       error_hash IS NOT NULL AS error, context_total_tokens AS contextTokens
                FROM spans WHERE {span_filter} {selection}
                ORDER BY {order}, span_id LIMIT 20""",
            *params,
        )
        for row in rows:
            span_id = row["spanId"]
            if span_id in sampled:
                continue
            sampled.add(span_id)
            sample: dict[str, object] = dict(
                row, kind=_excerpt(row["kind"], 80), error=bool(row["error"])
            )
            fit_highlight("spanHighlights", samples, sample, [span_id])
    if not graph:
        # A thread outside this audit window has no stored graph. Show its
        # sampled span kinds as independent highlights.
        labels = sorted({str(sample["kind"]) for sample in samples})[:6] or ["Thread"]
        nodes = [
            f'n{i}["{"".join(c for c in label if c.isalnum() or c in " _-")[:24]}"]'
            for i, label in enumerate(labels)
        ]
        fit("mermaid", "flowchart TD\n" + "\n".join(nodes))
    return EvidencePacket(thread_id, harness, text, frozenset(evidence_ids))
