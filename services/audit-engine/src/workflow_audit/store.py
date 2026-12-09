import json
import sqlite3
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from workflow_audit_contracts import (
    AuditFinding,
    EvidenceRef,
    GraphIR,
    OrchestrationTree,
    ProfileRef,
)

from .analysis import Analysis
from .config import Settings, profile_ref
from .graphs import ExecutionGraph, compact_mermaid
from .ingest import _read_transaction
from .startup import StartupAudit
from .telemetry import Severity, Snapshot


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


_FINDING_INSERT = """INSERT INTO findings VALUES (
    :id, :run_id, :ruleId, :tier, :severity, :category, :threadId, :harness, :regime, :json
)"""


def _finding_row(
    wire: dict[str, object],
    run_id: str,
    tier: int,
    category: str,
    harness: str | None,
    regime: str | None = None,
) -> dict[str, object]:
    columns = {"run_id": run_id, "tier": tier, "category": category, "harness": harness}
    return dict(wire, **columns, regime=regime, json=encode(wire))


def _finding(
    id_: str,
    rule: str,
    thread_id: str,
    severity: Severity,
    message: str,
    refs: list[EvidenceRef],
    **fields: object,
) -> AuditFinding:
    identity = {"schemaVersion": 1, "id": id_, "ruleId": rule, "threadId": thread_id}
    return AuditFinding.model_validate(
        dict(identity, severity=severity, message=message, evidenceRefs=refs, **fields)
    )


def _findings(
    run: Run,
    analysis: Analysis,
    snapshot: Snapshot,
    settings: Settings,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    rows, report = [], []
    default_profile = settings.profile.profile_id, settings.profile.profile_version
    for position, signal in enumerate(analysis.signals):
        key = signal.profile_key or default_profile
        profile = settings.profiles.get(key)
        binding = (
            profile_ref(profile)
            if profile
            else ProfileRef.model_validate(
                {"profileId": key[0], "profileVersion": key[1]}
            )
        )
        finding = _finding(
            _identity(run, "finding", position),
            signal.rule,
            signal.thread_id,
            signal.severity,
            signal.message,
            signal.refs,
            profile=binding,
        )
        thread = snapshot.threads.get(signal.thread_id)
        harness = thread.summary.harness if thread else None
        regime = (
            profile.review_regime.regime_id
            if profile and signal.category == "governance"
            else None
        )
        wire = finding.model_dump(mode="json", by_alias=True, exclude_unset=True)
        rows.append(_finding_row(wire, run.id, 0, signal.category, harness, regime))
        report.append(wire)
    return rows, report


def _graph_rows(run: Run, analysis: Analysis) -> Iterator[tuple[str, ...]]:
    entries = (
        (thread_id, graph)
        for thread_id, graphs in analysis.graphs.items()
        for graph in graphs
    )
    for position, (thread_id, entry) in enumerate(entries):
        if isinstance(entry, ExecutionGraph):
            value = graph = entry.to_graph()
            kind = "single_thread"
        else:
            value, graph, kind = entry, entry.graph, "orchestration_tree"
        wire = value.model_dump(mode="json", by_alias=True, exclude_unset=True)
        graph_id = _identity(run, "graph", position)
        mermaid, payload = compact_mermaid(graph), encode(wire)
        yield graph_id, run.id, thread_id, kind, mermaid, payload


def _write_metrics(
    connection: sqlite3.Connection,
    run: Run,
    scores: list[dict[str, object]],
    startup: list[dict[str, object]],
) -> None:
    context = {"run_id": run.id, "captured_at": run.completed_ms}
    startup_rows = (
        dict(audit, **context, detail_json=encode(audit["detail"])) for audit in startup
    )
    connection.executemany(
        """INSERT INTO thread_scores VALUES (
            :run_id, :threadId, :harness, :totalTokens, :cacheReadTokens,
            :wasteTokensEst, :wasteRatio, :outlierScore, :loopCount, :findingCount
        )""",
        (dict(score, run_id=run.id) for score in scores),
    )
    connection.executemany(
        """INSERT INTO startup_audits VALUES (
            :run_id, :harness, :captured_at, :instructionChars, :skillFrontmatterChars,
            :mcpToolCount, :mcpSchemaTokensEst, :budgetChars, :overBudget, :detail_json
        )""",
        startup_rows,
    )


def initialize(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("BEGIN IMMEDIATE")
    schema = files("workflow_audit").joinpath("audit.sql").read_text(encoding="utf-8")
    schema_meta, *tables = schema.split(";")
    connection.execute(schema_meta)
    connection.execute(
        "INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', '1')"
    )
    version = connection.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if version[0] != "1":
        raise ValueError("Unsupported audit.sqlite schema version")
    for statement in tables:
        if statement.strip():
            connection.execute(statement)


@contextmanager
def _write_database(
    path: Path, *, existing: bool = False
) -> Generator[sqlite3.Connection]:
    target = path.as_uri() + "?mode=rw" if existing else path
    with closing(sqlite3.connect(target, uri=existing, timeout=30)) as db, db:
        initialize(db)
        yield db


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
    scores = [score.to_wire() for score in analysis.scores]
    startup_report = [audit.to_wire() for audit in startup]
    path = settings.data_dir / "audit.sqlite"
    ingest = settings.data_dir / "ingest.sqlite"
    if path.exists() and path.samefile(ingest):
        raise ValueError("audit.sqlite and ingest.sqlite must be separate files")
    with _write_database(path) as connection:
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
        connection.executemany(_FINDING_INSERT, findings)
        connection.executemany(
            "INSERT INTO graphs VALUES (?, ?, ?, ?, ?, ?)", _graph_rows(run, analysis)
        )
        _write_metrics(connection, run, scores, startup_report)
    return {
        "runId": run.id,
        "tierMax": 0,
        "windowStartMs": run.start_ms,
        "windowEndMs": run.end_ms,
        "profile": profile_ref(settings.profile).model_dump(),
        **summary,
        "findings": finding_report,
        "threadScores": scores,
        "startupAudits": startup_report,
    }


def stored_mermaid(path: Path, thread_id: str) -> str | None:
    if not path.is_file():
        return None
    with _read_transaction(path) as connection:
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
