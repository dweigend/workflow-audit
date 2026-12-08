import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from workflow_audit_contracts import (
    AuditFinding,
    GraphIR,
    OrchestrationTree,
    ProfileRef,
)

from .analysis import Analysis
from .config import Settings, profile_ref
from .graphs import ExecutionGraph, compact_mermaid
from .startup import StartupAudit
from .telemetry import Snapshot


def encode(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True)
class Run:
    id: str
    started_ms: int
    start_ms: int
    end_ms: int
    completed_ms: int


def new_run(started_ms: int, start_ms: int, end_ms: int, completed_ms: int) -> Run:
    return Run(uuid4().hex, started_ms, start_ms, end_ms, completed_ms)


def _identity(run: Run, section: str, position: int) -> str:
    return f"{run.id}:{section}:{position}"


def _findings(
    run: Run,
    analysis: Analysis,
    snapshot: Snapshot,
    settings: Settings,
) -> tuple[list[tuple[object, ...]], list[dict[str, object]]]:
    rows: list[tuple[object, ...]] = []
    report = []
    for position, signal in enumerate(analysis.signals):
        key = signal.profile_key or (
            settings.profile.profile_id,
            settings.profile.profile_version,
        )
        profile = settings.profiles.get(key)
        binding = (
            profile_ref(profile)
            if profile
            else ProfileRef.model_validate(
                {"profileId": key[0], "profileVersion": key[1]}
            )
        )
        finding = AuditFinding.model_validate(
            {
                "schemaVersion": 1,
                "id": _identity(run, "finding", position),
                "ruleId": signal.rule,
                "threadId": signal.thread_id,
                "severity": signal.severity,
                "message": signal.message,
                "evidenceRefs": signal.refs,
                "profile": binding,
            }
        )
        thread = snapshot.threads.get(signal.thread_id)
        harness = thread.summary.harness if thread else None
        regime = (
            profile.review_regime.regime_id
            if profile and signal.category == "governance"
            else None
        )
        wire = finding.model_dump(mode="json", by_alias=True, exclude_unset=True)
        rows.append(
            (
                finding.id,
                run.id,
                finding.rule_id,
                0,
                finding.severity,
                signal.category,
                finding.thread_id,
                harness,
                regime,
                encode(wire),
            )
        )
        report.append(wire)
    return rows, report


def _write_graphs(connection: sqlite3.Connection, run: Run, analysis: Analysis) -> None:
    def rows() -> Iterator[tuple[str, str, str, str, str, str]]:
        position = 0
        for thread_id, graphs in analysis.graphs.items():
            for entry in graphs:
                if isinstance(entry, ExecutionGraph):
                    value = graph = entry.to_graph()
                    kind = "single_thread"
                else:
                    value, graph, kind = entry, entry.graph, "orchestration_tree"
                # Graph builders assemble M0 models from validated input and
                # generated links. Keep their wire aliases and omitted fields.
                wire = value.model_dump(mode="json", by_alias=True, exclude_unset=True)
                yield (
                    _identity(run, "graph", position),
                    run.id,
                    thread_id,
                    kind,
                    compact_mermaid(graph),
                    encode(wire),
                )
                position += 1

    connection.executemany("INSERT INTO graphs VALUES (?, ?, ?, ?, ?, ?)", rows())


def _write_scores(
    connection: sqlite3.Connection,
    run: Run,
    analysis: Analysis,
    startup: list[StartupAudit],
) -> None:
    connection.executemany(
        "INSERT INTO thread_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (
                run.id,
                s.thread_id,
                s.harness,
                s.total_tokens,
                s.cache_read_tokens,
                s.waste_tokens,
                s.waste_ratio,
                s.outlier_score,
                s.loop_count,
                s.finding_count,
            )
            for s in analysis.scores
        ),
    )
    connection.executemany(
        "INSERT INTO startup_audits VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (
                run.id,
                s.harness,
                run.completed_ms,
                s.instruction_chars,
                s.skill_frontmatter_chars,
                s.mcp_tool_count,
                s.mcp_schema_tokens_est,
                s.budget_chars,
                s.over_budget,
                encode(s.detail),
            )
            for s in startup
        ),
    )


def _initialize(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("BEGIN IMMEDIATE")
    schema = files("workflow_audit").joinpath("audit.sql").read_text(encoding="utf-8")
    connection.execute(schema.split(";", 1)[0])
    connection.execute(
        "INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', '1')"
    )
    version = connection.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if version[0] != "1":
        raise ValueError("Unsupported audit.sqlite schema version")
    uncommented = "\n".join(line.partition("--")[0] for line in schema.splitlines())
    for statement in uncommented.split(";")[1:]:
        if statement.strip():
            connection.execute(statement)


def write_run(
    run: Run,
    analysis: Analysis,
    startup: list[StartupAudit],
    snapshot: Snapshot,
    settings: Settings,
) -> dict[str, object]:
    """Publish a complete run atomically and return its report."""
    findings, finding_report = _findings(run, analysis, snapshot, settings)
    summary = {
        "threadCount": len(analysis.scores),
        "findingCount": len(findings),
        "outlierThreadIds": analysis.outlier_ids,
        "startupHarnessCount": len(startup),
    }
    path = settings.data_dir / "audit.sqlite"
    ingest = settings.data_dir / "ingest.sqlite"
    if path.exists() and path.samefile(ingest):
        raise ValueError("audit.sqlite and ingest.sqlite must be separate files")
    with closing(sqlite3.connect(path, timeout=30)) as connection, connection:
        _initialize(connection)
        connection.execute(
            "INSERT INTO audit_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run.id,
                run.started_ms,
                run.completed_ms,
                run.start_ms,
                run.end_ms,
                settings.profile.profile_id,
                0,
                encode(summary),
            ),
        )
        connection.executemany(
            "INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", findings
        )
        _write_graphs(connection, run, analysis)
        _write_scores(connection, run, analysis, startup)
    return {
        "runId": run.id,
        "tierMax": 0,
        "windowStartMs": run.start_ms,
        "windowEndMs": run.end_ms,
        "profile": profile_ref(settings.profile).model_dump(),
        **summary,
        "findings": finding_report,
        "threadScores": [score.to_wire() for score in analysis.scores],
        "startupAudits": [audit.to_wire() for audit in startup],
    }


def stored_mermaid(path: Path, thread_id: str) -> str | None:
    if not path.is_file():
        return None
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as connection:
        row = connection.execute(
            """SELECT g.kind, g.graph_json
               FROM graphs g JOIN audit_runs r USING (run_id)
               WHERE g.thread_id = ? AND r.completed_at_ms IS NOT NULL
               ORDER BY r.completed_at_ms DESC, r.started_at_ms DESC, r.run_id,
                        CASE g.kind WHEN 'orchestration_tree' THEN 0 ELSE 1 END
               LIMIT 1""",
            (thread_id,),
        ).fetchone()
        if row is None:
            return None
        kind, graph_json = row
        wire = json.loads(graph_json)
        graph = (
            OrchestrationTree.from_wire(wire).graph
            if kind == "orchestration_tree"
            else GraphIR.from_wire(wire)
        )
        return compact_mermaid(graph)
