import sqlite3
from dataclasses import dataclass

from .graphs import COMPACT_MERMAID_MAX_BYTES
from .queries import CompletedRun, findings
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
    score = audit.execute(
        """SELECT total_tokens, waste_tokens_est, loop_count FROM thread_scores
           WHERE run_id = ? AND thread_id = ?""",
        (run.id, thread_id),
    ).fetchone()
    start, end = (run.start_ms, run.end_ms) if score else (None, None)
    span_filter = "thread_id = ? AND (? IS NULL OR started_at_ms BETWEEN ? AND ?)"
    params = (thread_id, start, start, end)
    count, input_tokens, output, cached, cache_write, peak, errors, error_signatures = (
        ingest.execute(
            f"""SELECT count(*), coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0),
                   coalesce(sum(cache_read_tokens), 0), coalesce(sum(cache_write_tokens), 0),
                   max(context_total_tokens), count(error_hash), count(DISTINCT error_hash)
            FROM spans WHERE {span_filter}""",
            params,
        ).fetchone()
    )
    packet: dict[str, object] = {
        "threadId": thread_id,
        "harness": harness,
        "startedAtMs": started_ms,
        "endedAtMs": ended_ms,
        "spanCount": count,
        "errorSpanCount": errors,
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

    if score:
        fit("auditWindow", {"startMs": start, "endMs": end})
        fit(
            "auditScore",
            dict(zip(("totalTokens", "wasteTokensEst", "loopCount"), score)),
        )
    if errors:
        fit("distinctErrorSignatures", error_signatures)
    fit(
        "tokenColumns",
        {
            "input": input_tokens,
            "output": output,
            "cacheRead": cached,
            "cacheWrite": cache_write,
            "peakContext": peak,
        },
    )
    graph = audit.execute(
        """SELECT substr(mermaid_compact, 1, ?) FROM graphs
           WHERE run_id = ? AND thread_id = ?
           ORDER BY CASE kind WHEN 'orchestration_tree' THEN 0 ELSE 1 END, graph_id
           LIMIT 1""",
        (COMPACT_MERMAID_MAX_BYTES, run.id, thread_id),
    ).fetchone()
    if graph:
        fit("mermaid", graph[0])

    evidence_ids = {thread_id}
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
        if fit("deterministicFindings", [*highlights, highlight]):
            highlights.append(highlight)
            evidence_ids.update(span_ids)

    samples: list[dict[str, object]] = []
    sampled: set[str] = set()
    for selection, order in (
        ("AND error_hash IS NOT NULL", "started_at_ms DESC"),
        ("AND context_total_tokens IS NOT NULL", "context_total_tokens DESC"),
        ("", "started_at_ms DESC"),
    ):
        for span_id, kind, tool, has_error, context in ingest.execute(
            f"""SELECT span_id, kind, substr(tool_name, 1, 80),
                       error_hash IS NOT NULL, context_total_tokens
                FROM spans WHERE {span_filter} {selection}
                ORDER BY {order}, span_id LIMIT 20""",
            params,
        ):
            if span_id in sampled:
                continue
            sampled.add(span_id)
            sample = {
                "spanId": span_id,
                "kind": _excerpt(kind, 80),
                "tool": tool,
                "error": bool(has_error),
                "contextTokens": context,
            }
            if fit("spanHighlights", [*samples, sample]):
                samples.append(sample)
                evidence_ids.add(span_id)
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
