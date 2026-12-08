import json
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from workflow_audit_contracts import AuditFinding

from .config import RunnerOptions, Settings, Task
from .pruner import EvidencePacket, prune
from .queries import completed_run, outliers, read_database
from .runners import Rubric, run_rubric
from .store import encode
from .telemetry import ref


@contextmanager
def _lock(audit: Path):
    # Serialize diagnosis batches so simultaneous invocations do not spend quota
    # on the same thread. Ordinary audit reads and runs use their SQLite locks.
    try:
        import fcntl
    except ImportError as error:
        raise ValueError("Live diagnosis requires Linux and bubblewrap") from error

    with audit.with_suffix(".diagnose.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _rule_prefix(task: Task) -> str:
    return f"llm-{task.replace('_', '-')}-"


def _diagnosed(db: sqlite3.Connection, run_id: str, thread_id: str, task: Task) -> bool:
    has_markers = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'diagnoses'"
    ).fetchone()
    if (
        has_markers
        and db.execute(
            "SELECT 1 FROM diagnoses WHERE run_id = ? AND thread_id = ? AND task = ?",
            (run_id, thread_id, task),
        ).fetchone()
    ):
        return True
    prefix = _rule_prefix(task)
    return (
        db.execute(
            """SELECT 1 FROM findings WHERE run_id = ? AND thread_id = ? AND tier > 0
           AND substr(rule_id, 1, ?) = ? LIMIT 1""",
            (run_id, thread_id, len(prefix), prefix),
        ).fetchone()
        is not None
    )


def _save(
    audit: Path, run_id: str, task: Task, packet: EvidencePacket, rubric: Rubric
) -> list[dict[str, object]]:
    prefix = _rule_prefix(task)
    tier = 2 if task == "deep_diagnosis" else 1
    findings = [
        AuditFinding.model_validate(
            {
                "schemaVersion": 1,
                "id": f"{run_id}:llm:{task}:{packet.thread_id}:{position}",
                "ruleId": prefix + finding.rule,
                "threadId": packet.thread_id,
                "severity": finding.severity,
                "message": finding.message,
                "evidenceRefs": [
                    ref(packet.thread_id, evidence_id)
                    for evidence_id in dict.fromkeys(finding.evidence_ids)
                ],
            }
        )
        for position, finding in enumerate(rubric.findings)
    ]
    report = [finding.to_wire() for finding in findings]
    with (
        closing(
            sqlite3.connect(audit.as_uri() + "?mode=rw", uri=True, timeout=30)
        ) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS diagnoses (
               run_id TEXT NOT NULL, thread_id TEXT NOT NULL, task TEXT NOT NULL,
               PRIMARY KEY (run_id, thread_id, task))"""
        )
        current = db.execute(
            "SELECT 1 FROM audit_runs WHERE run_id = ? AND completed_at_ms IS NOT NULL",
            (run_id,),
        ).fetchone()
        if current is None:
            raise ValueError(f"Audit run {run_id!r} no longer exists")
        db.execute(
            """DELETE FROM findings WHERE run_id = ? AND thread_id = ? AND tier = ?
               AND substr(rule_id, 1, ?) = ?""",
            (run_id, packet.thread_id, tier, len(prefix), prefix),
        )
        db.executemany(
            "INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    finding.id,
                    run_id,
                    finding.rule_id,
                    tier,
                    finding.severity,
                    "diagnosis",
                    packet.thread_id,
                    packet.harness,
                    None,
                    encode(wire),
                )
                for finding, wire in zip(findings, report, strict=True)
            ),
        )
        db.execute(
            "INSERT OR IGNORE INTO diagnoses VALUES (?, ?, ?)",
            (run_id, packet.thread_id, task),
        )
        db.execute(
            """UPDATE audit_runs SET
                   tier_max = coalesce((SELECT max(tier) FROM findings WHERE run_id = ?), 0),
                   summary_json = json_set(summary_json, '$.findingCount',
                           (SELECT count(*) FROM findings WHERE run_id = ?))
               WHERE run_id = ?""",
            (run_id, run_id, run_id),
        )
    return report


def diagnose(
    settings: Settings,
    options: RunnerOptions,
    task: Task,
    *,
    thread_id: str | None,
    top: int | None,
    dry_run: bool,
    force: bool,
) -> dict[str, object]:
    audit = (settings.data_dir / "audit.sqlite").resolve()
    ingest = settings.data_dir / "ingest.sqlite"
    if not audit.is_file():
        raise ValueError("audit.sqlite is missing. Run workflow-audit run first.")
    if not dry_run and ingest.is_file() and audit.samefile(ingest):
        raise ValueError("audit.sqlite and ingest.sqlite must be separate files")
    cap = settings.overlay.llm.max_top
    if top is not None and top > cap:
        raise ValueError(f"--top {top} exceeds [llm] max_top ({cap})")

    results: list[dict[str, object]] = []
    packets: list[tuple[dict[str, object], EvidencePacket]] = []
    with nullcontext() if dry_run else _lock(audit):
        with read_database(audit) as audit_db:
            run = completed_run(audit_db)
            threads = (
                [thread_id]
                if thread_id is not None
                else [
                    str(row["threadId"])
                    for row in outliers(audit_db, run.id, limit=top or 0)
                ]
            )
            if threads:
                with read_database(ingest) as ingest_db:
                    for thread in threads:
                        result: dict[str, object] = {"threadId": thread}
                        results.append(result)
                        if not force and _diagnosed(audit_db, run.id, thread, task):
                            result["status"] = "skipped"
                        else:
                            packet = prune(
                                audit_db,
                                ingest_db,
                                run,
                                thread,
                                options.max_pruned_chars,
                            )
                            result["estimatedTokens"] = packet.estimated_tokens
                            if dry_run:
                                result.update(
                                    status="dry-run",
                                    evidencePacket=json.loads(packet.text),
                                )
                            else:
                                packets.append((result, packet))
        for result, packet in packets:
            try:
                rubric = run_rubric(options, task, packet)
            except ValueError as error:
                raise ValueError(
                    f"Diagnosis for {packet.thread_id!r}: {error}"
                ) from error
            report = _save(audit, run.id, task, packet, rubric)
            result.update(status="diagnosed", findings=report)
    return {
        "runId": run.id,
        "task": task,
        "runner": options.runner,
        "model": options.model or "runner default",
        "effort": options.effort,
        "timeoutSeconds": options.timeout_seconds,
        "maxPrunedChars": options.max_pruned_chars,
        "tier": 2 if task == "deep_diagnosis" else 1,
        "threads": results,
    }
