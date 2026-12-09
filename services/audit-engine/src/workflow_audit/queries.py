import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .analysis import Score
from .ingest import _read_transaction

SEVERITY_ORDER = "CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END"


@contextmanager
def read_database(path: Path):
    if not path.is_file():
        raise ValueError(f"{path.name} is missing from {path.parent}")
    with _read_transaction(path) as db:
        yield db


@dataclass(frozen=True)
class CompletedRun:
    id: str
    profile_id: str
    start_ms: int
    end_ms: int
    completed_ms: int
    tier_max: int


def _select_rows(
    db: sqlite3.Connection, query: str, *parameters: object
) -> sqlite3.Cursor:
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(query, parameters)


def completed_run(db: sqlite3.Connection, run_id: str | None = None) -> CompletedRun:
    row = db.execute(
        """SELECT run_id, profile_id, window_start_ms, window_end_ms, completed_at_ms, tier_max
           FROM audit_runs WHERE completed_at_ms IS NOT NULL AND (:run_id IS NULL OR run_id = :run_id)
           ORDER BY completed_at_ms DESC, started_at_ms DESC, run_id LIMIT 1""",
        {"run_id": run_id},
    ).fetchone()
    if row is None:
        message = (
            "No completed audit run. Run workflow-audit run first."
            if run_id is None
            else f"No completed audit run {run_id!r}"
        )
        raise ValueError(message)
    return CompletedRun(*row)


def outliers(
    db: sqlite3.Connection,
    run_id: str,
    *,
    limit: int,
    harness: str | None = None,
    min_score: float = 0,
) -> list[dict[str, object]]:
    return [
        Score(*row).to_wire()
        for row in db.execute(
            """SELECT thread_id, harness, total_tokens, cache_read_tokens, waste_tokens_est,
                      waste_ratio, outlier_score, loop_count, finding_count
               FROM json_each(
                   (SELECT summary_json FROM audit_runs WHERE run_id = :run_id), '$.outlierThreadIds'
               ) AS ranked
               JOIN thread_scores ON thread_id = ranked.value
               WHERE run_id = :run_id AND outlier_score >= :min_score
                 AND (:harness IS NULL OR harness = :harness)
               ORDER BY ranked.key LIMIT :limit""",
            {
                "run_id": run_id,
                "min_score": min_score,
                "harness": harness,
                "limit": limit,
            },
        )
    ]


def findings(
    db: sqlite3.Connection,
    run_id: str,
    *,
    thread_id: str | None = None,
    rule: str | None = None,
    severity: str | None = None,
    tier: int | None = None,
    limit: int,
) -> list[dict[str, object]]:
    filters = {"thread": thread_id, "rule": rule, "severity": severity, "tier": tier}
    rows = db.execute(
        f"""SELECT tier, finding_json FROM findings
            WHERE run_id = :run_id
              AND (:thread IS NULL OR thread_id = :thread)
              AND (:rule IS NULL OR rule_id = :rule)
              AND (:severity IS NULL OR severity = :severity)
              AND (:tier IS NULL OR tier = :tier)
            ORDER BY {SEVERITY_ORDER}, rule_id, thread_id, finding_id LIMIT :limit""",
        dict(filters, run_id=run_id, limit=limit),
    )
    return [{"tier": row_tier, "finding": json.loads(wire)} for row_tier, wire in rows]


def _exists(db: sqlite3.Connection, query: str, *parameters: object) -> bool:
    return db.execute(query, parameters).fetchone() is not None


def summary(db: sqlite3.Connection, run: CompletedRun) -> dict[str, object]:
    counts = [
        {"ruleId": rule, "severity": severity, "count": count}
        for rule, severity, count in db.execute(
            f"""SELECT rule_id, severity, count(*) FROM findings WHERE run_id = ?
                GROUP BY rule_id, severity ORDER BY {SEVERITY_ORDER}, rule_id""",
            (run.id,),
        )
    ]
    thread_count = db.execute(
        "SELECT count(*) FROM thread_scores WHERE run_id = ?", (run.id,)
    ).fetchone()[0]
    startup = [
        dict(
            row,
            overBudget=bool(row["overBudget"]),
            mcpInventoryComplete=bool(row["mcpInventoryComplete"]),
        )
        for row in _select_rows(
            db,
            """SELECT harness, instruction_chars AS instructionChars,
                      skill_frontmatter_chars AS skillFrontmatterChars,
                      mcp_tool_count AS mcpToolCount,
                      mcp_schema_tokens_est AS mcpSchemaTokensEst,
                      budget_chars AS budgetChars, over_budget AS overBudget,
                      json_extract(detail_json, '$.mcpInventoryComplete') AS mcpInventoryComplete
               FROM startup_audits WHERE run_id = ? ORDER BY harness""",
            run.id,
        )
    ]
    return {
        "runId": run.id,
        "profileId": run.profile_id,
        "windowStartMs": run.start_ms,
        "windowEndMs": run.end_ms,
        "completedAtMs": run.completed_ms,
        "tierMax": run.tier_max,
        "threadCount": thread_count,
        "findingCount": sum(row["count"] for row in counts),
        "findingsByRuleAndSeverity": counts,
        "outliers": outliers(db, run.id, limit=5),
        "startupAudits": startup,
    }
