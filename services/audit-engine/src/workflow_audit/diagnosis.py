import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from .config import RunnerOptions, Settings, Task
from .pruner import EvidencePacket, prune
from .queries import _exists, completed_run, outliers, read_database
from .runners import Rubric, run_rubric
from .store import _FINDING_INSERT, _finding, _finding_row, _write_database
from .telemetry import ref


@contextmanager
def _lock(audit: Path) -> Generator[None]:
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


def _tier(task: Task) -> int:
    return 2 if task == "deep_diagnosis" else 1


def _diagnosed(db: sqlite3.Connection, run_id: str, thread_id: str, task: Task) -> bool:
    has_markers = _exists(
        db, "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'diagnoses'"
    )
    if has_markers and _exists(
        db,
        "SELECT 1 FROM diagnoses WHERE run_id = ? AND thread_id = ? AND task = ?",
        run_id,
        thread_id,
        task,
    ):
        return True
    prefix = _rule_prefix(task)
    return _exists(
        db,
        """SELECT 1 FROM findings WHERE run_id = ? AND thread_id = ? AND tier > 0
           AND substr(rule_id, 1, ?) = ? LIMIT 1""",
        run_id,
        thread_id,
        len(prefix),
        prefix,
    )


def _save(
    audit: Path, run_id: str, task: Task, packet: EvidencePacket, rubric: Rubric
) -> list[dict[str, object]]:
    prefix = _rule_prefix(task)
    tier = _tier(task)
    findings = []
    for position, finding in enumerate(rubric.findings):
        finding_id = f"{run_id}:llm:{task}:{packet.thread_id}:{position}"
        refs = [
            ref(packet.thread_id, evidence_id)
            for evidence_id in dict.fromkeys(finding.evidence_ids)
        ]
        findings.append(
            _finding(
                finding_id,
                prefix + finding.rule,
                packet.thread_id,
                finding.severity,
                finding.message,
                refs,
            )
        )
    report = [finding.to_wire() for finding in findings]
    with _write_database(audit, existing=True) as db:
        if not _exists(
            db,
            "SELECT 1 FROM audit_runs WHERE run_id = ? AND completed_at_ms IS NOT NULL",
            run_id,
        ):
            raise ValueError(f"Audit run {run_id!r} no longer exists")
        db.execute(
            """DELETE FROM findings WHERE run_id = ? AND thread_id = ? AND tier = ?
               AND substr(rule_id, 1, ?) = ?""",
            (run_id, packet.thread_id, tier, len(prefix), prefix),
        )
        db.executemany(
            _FINDING_INSERT,
            (
                _finding_row(wire, run_id, tier, "diagnosis", packet.harness)
                for wire in report
            ),
        )
        db.execute(
            "INSERT OR IGNORE INTO diagnoses VALUES (?, ?, ?)",
            (run_id, packet.thread_id, task),
        )
        db.execute(
            """UPDATE audit_runs SET
                   tier_max = coalesce((SELECT max(tier) FROM findings WHERE run_id = :run_id), 0),
                   summary_json = json_set(summary_json, '$.findingCount',
                           (SELECT count(*) FROM findings WHERE run_id = :run_id))
               WHERE run_id = :run_id""",
            {"run_id": run_id},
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
                            continue
                        packet = prune(
                            audit_db, ingest_db, run, thread, options.max_pruned_chars
                        )
                        result["estimatedTokens"] = packet.estimated_tokens
                        if dry_run:
                            result.update(
                                status="dry-run", evidencePacket=json.loads(packet.text)
                            )
                            continue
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
        "tier": _tier(task),
        "threads": results,
    }
