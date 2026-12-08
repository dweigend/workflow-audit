import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .analysis import Score

SEVERITY_ORDER = "CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END"


@contextmanager
def read_database(path: Path):
    if not path.is_file():
        raise ValueError(f"{path.name} is missing from {path.parent}")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        yield db


@dataclass(frozen=True)
class CompletedRun:
    id: str
    profile_id: str
    start_ms: int
    end_ms: int
    completed_ms: int
    tier_max: int


def completed_run(db: sqlite3.Connection, run_id: str | None = None) -> CompletedRun:
    row = db.execute(
        """SELECT run_id, profile_id, window_start_ms, window_end_ms, completed_at_ms, tier_max
           FROM audit_runs WHERE completed_at_ms IS NOT NULL AND (? IS NULL OR run_id = ?)
           ORDER BY completed_at_ms DESC, started_at_ms DESC, run_id LIMIT 1""",
        (run_id, run_id),
    ).fetchone()
    if row is None:
        if run_id is not None:
            raise ValueError(f"No completed audit run {run_id!r}")
        raise ValueError("No completed audit run. Run workflow-audit run first.")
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
                   (SELECT summary_json FROM audit_runs WHERE run_id = ?), '$.outlierThreadIds'
               ) AS ranked
               JOIN thread_scores ON thread_id = ranked.value
               WHERE run_id = ? AND outlier_score >= ?
                 AND (? IS NULL OR harness = ?)
               ORDER BY ranked.key LIMIT ?""",
            (run_id, run_id, min_score, harness, harness, limit),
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
    return [
        {"tier": row_tier, "finding": json.loads(wire)}
        for row_tier, wire in db.execute(
            f"""SELECT tier, finding_json FROM findings
                WHERE run_id = ? AND (? IS NULL OR thread_id = ?) AND (? IS NULL OR rule_id = ?)
                  AND (? IS NULL OR severity = ?) AND (? IS NULL OR tier = ?)
                ORDER BY {SEVERITY_ORDER}, rule_id, thread_id, finding_id LIMIT ?""",
            (
                run_id,
                thread_id,
                thread_id,
                rule,
                rule,
                severity,
                severity,
                tier,
                tier,
                limit,
            ),
        )
    ]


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
        {
            "harness": harness,
            "instructionChars": instructions,
            "skillFrontmatterChars": skills,
            "mcpToolCount": tools,
            "mcpSchemaTokensEst": tokens,
            "budgetChars": budget,
            "overBudget": bool(over),
            "mcpInventoryComplete": bool(complete),
        }
        for harness, instructions, skills, tools, tokens, budget, over, complete in db.execute(
            """SELECT harness, instruction_chars, skill_frontmatter_chars, mcp_tool_count,
                      mcp_schema_tokens_est, budget_chars, over_budget,
                      json_extract(detail_json, '$.mcpInventoryComplete')
               FROM startup_audits WHERE run_id = ? ORDER BY harness""",
            (run.id,),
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
