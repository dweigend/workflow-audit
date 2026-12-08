import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from workflow_audit.cli import main

BASE = time.time_ns() // 1_000_000 - 60_000
SCHEMA = Path(__file__).resolve().parents[2] / "ingest/src/workflow_ingest/schema.sql"


def _thread(
    db: sqlite3.Connection,
    thread: str,
    *,
    source: str = "t3",
    model: str = "implementer-v1",
    native: str | None = None,
    worktree: bool = False,
) -> None:
    db.execute(
        """INSERT INTO threads(
            thread_id,source_id,harness,title,started_at_ms,updated_at_ms,project_key,
            worktree_flag,summary_json,native_session_id,worktree_strategy,worktree_trigger,
            workspace_root_hash
        ) VALUES (?,?,?,?,?,?,'sample-project',?,'{}',?,?,?,'sample-root')""",
        (
            thread,
            source,
            "codex",
            thread,
            BASE,
            BASE + 2000,
            worktree,
            native,
            "worktree" if worktree else "root",
            "workspace_preparation",
        ),
    )
    _span(
        db,
        thread,
        1,
        "llm",
        executed_model=model,
        input_tokens=100,
        cache_write_tokens=40,
    )


def _span(
    db: sqlite3.Connection, thread: str, at: int, kind: str, **fields: object
) -> str:
    span_id = f"{thread}-{at}"
    source = db.execute(
        "SELECT source_id FROM threads WHERE thread_id=?", (thread,)
    ).fetchone()[0]
    wire = {
        "turnId": "sample-turn",
        "evidence": [{"locator": f"{source}:span:{span_id}"}],
    }
    columns = {
        "span_id": span_id,
        "thread_id": thread,
        "source_id": source,
        "harness": "codex",
        "kind": kind,
        "started_at_ms": BASE + at,
        "span_json": json.dumps(wire),
        **fields,
    }
    names = ",".join(columns)
    slots = ",".join("?" for _ in columns)
    db.execute(f"INSERT INTO spans({names}) VALUES ({slots})", tuple(columns.values()))
    return span_id


def _file(
    db: sqlite3.Connection,
    thread: str,
    span_id: str,
    op: str,
    path: str = "src/parser.py",
    added: int = 0,
    deleted: int = 0,
) -> None:
    kind = "test" if path.startswith("tests/") else "prod"
    db.execute(
        "INSERT INTO span_file_ops VALUES (?,?,?,?,?,?,?,?,NULL)",
        (f"{span_id}:{path}", span_id, thread, path, op, kind, added, deleted),
    )


@pytest.fixture
def store(tmp_path: Path) -> Path:
    with closing(sqlite3.connect(tmp_path / "ingest.sqlite")) as db:
        db.executescript(SCHEMA.read_text())
        db.execute("INSERT INTO schema_meta VALUES ('schema_version','1')")
        _thread(db, "main", native="native-session")
        _thread(db, "native-main", source="desktop-log", native="native-session")
        _thread(db, "worker", worktree=True)
        _thread(db, "review", model="reviewer-v1", worktree=True)
        _thread(db, "quiet", worktree=True)
        db.executemany(
            "INSERT INTO delegations VALUES (?, 'main', ?, 'app_owned', ?, 'completed', ?, ?)",
            [
                ("impl-call", "worker", "implementation", BASE, BASE + 300),
                ("review-call", "review", "reviewer", BASE + 105, BASE + 300),
            ],
        )
        _span(db, "native-main", 15, "tool", result_tokens_est=9000)
        _span(db, "main", 10, "user")
        _span(db, "main", 20, "tool", tool_name="describe", result_tokens_est=8001)
        _span(db, "main", 25, "llm", context_total_tokens=600, cache_write_tokens=40)
        _span(db, "main", 30, "compaction")
        _span(db, "main", 35, "llm", context_total_tokens=200)
        for at in (40, 50, 80):
            span = _span(
                db,
                "main",
                at,
                "tool",
                tool_name="Read",
                tool_args_hash="read",
                result_hash="same",
            )
            _file(db, "main", span, "read")
        _file(
            db,
            "main",
            _span(db, "main", 60, "file_change", duration_ms=25),
            "write",
            added=50,
        )
        _file(
            db,
            "main",
            _span(db, "main", 62, "file_change"),
            "write",
            "tests/test_parser.py",
            20,
        )
        _file(db, "worker", _span(db, "worker", 70, "file_change"), "edit", added=2)
        _file(db, "main", _span(db, "main", 75, "checkpoint"), "edit", added=3000)
        for at in (90, 100):
            span = _span(
                db,
                "main",
                at,
                "tool",
                tool_name="Read",
                tool_args_hash="bad",
                error_hash="same-error",
            )
            _file(db, "main", span, "read")
        _file(
            db,
            "main",
            _span(db, "main", 105, "file_change"),
            "edit",
            added=10,
            deleted=5,
        )
        _span(db, "main", 110, "done")
        _span(db, "main", 120, "verification", exit_code=1)
        _span(db, "main", 130, "done")
        _span(db, "main", 140, "verification", exit_code=0)
        _span(db, "main", 150, "done")
        _file(db, "quiet", _span(db, "quiet", 800, "checkpoint"), "write", added=1000)
        _file(db, "review", _span(db, "review", 900, "file_change"), "edit", added=2)
        db.executemany(
            """INSERT INTO git_commits
               (repo_key,commit_sha,committed_at_ms,insertions,deletions,prod_insertions,
                prod_deletions,repo_root_hash) VALUES ('sample-repo',?,?,?,?,?,?,'sample-root')""",
            [
                ("ordinary", BASE + 170, 35, 10, 30, 10),
                ("merge", BASE + 171, None, None, None, None),
            ],
        )
        db.executemany(
            """INSERT INTO thread_provenance (
                   thread_id,source_id,skills_available_json,skills_loaded_json,
                   expected_instructions_json,delivered_instructions_json
               ) VALUES (?,?,?,?,?,?)""",
            [
                (
                    "native-main",
                    "desktop-log",
                    '["probe"]',
                    '["probe"]',
                    '["policy/AGENTS.md","CLAUDE.md"]',
                    '["policy/AGENTS.md"]',
                ),
                ("worker", "t3", '["probe","other"]', '["other"]', None, None),
                ("quiet", "t3", '["probe"]', None, '["AGENTS.md"]', None),
            ],
        )
        db.commit()
    return tmp_path


def _cli(
    store: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    *args: str,
    fmt: str = "json",
) -> str:
    assert (
        main(
            [
                command,
                "--data-dir",
                str(store),
                "--overlay",
                str(store / "overlay"),
                "--format",
                fmt,
                *args,
            ]
        )
        == 0
    )
    return capsys.readouterr().out


def test_macros_report_measured_activity_and_both_formats(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reports = {}
    headings = {
        "carry-cost": "Quartiles",
        "churn": "Complexity Trend",
        "worktrees": "Classifications",
        "review-amp": "Dyads",
        "hotspots": "Ranking",
        "attribution": "Instruction Delivery",
        "forensics": "Episodes",
    }
    for command, heading in headings.items():
        args = ("native-session",) if command == "forensics" else ()
        reports[command] = json.loads(_cli(store, capsys, command, *args))
        markdown = _cli(store, capsys, command, *args, fmt="markdown")
        assert markdown.startswith("# ")
        assert f"## {heading.lower()}" in markdown.lower()

    carry = reports["carry-cost"]["toolResults"][0]
    assert (carry["carryCostTokens"], carry["remainingLlmTurns"]) == (16_002, 1)
    assert reports["carry-cost"]["threads"][0]["contextGrowthRatio"] == 6.0
    churn = reports["churn"]
    totals = churn["totals"][0]
    assert (totals["featureProdLoc"], totals["nonFeatureLoc"], totals["reworkLoc"]) == (
        54,
        20,
        15,
    )
    assert [row["commitSha"] for row in churn["commitBursts"]] == ["ordinary"]
    assert churn["complexityTrend"][0]["maxDelegationDepth"] == 1
    assert {
        row["classification"] for row in reports["worktrees"]["classifications"]
    } == {
        "justified_concurrent_write",
        "read_only_worktree",
        "single_writer_overhead",
    }
    dyad = reports["review-amp"]["dyads"][0]
    assert (dyad["reviewerModel"], dyad["implementerModel"]) == (
        "reviewer-v1",
        "implementer-v1",
    )
    hotspot = reports["hotspots"]["ranking"][0]
    assert hotspot["label"] == "src/parser.py"
    assert [
        hotspot[key]
        for key in (
            "duplicateFetches",
            "identicalErrorRetries",
            "unverifiedDone",
            "contradictedDone",
        )
    ] == [1, 1, 1, 1]
    attribution = reports["attribution"]
    delivery = {row["instruction"]: row for row in attribution["instructionDelivery"]}
    assert (
        delivery["AGENTS.md"]["deliveryRate"],
        delivery["CLAUDE.md"]["deliveryRate"],
    ) == (1, 0)
    assert delivery["AGENTS.md"]["expectedThreads"] == 2
    lift = attribution["skillLoadLift"][0]
    assert (lift["skill"], lift["loadedThreads"], lift["baselineThreads"]) == (
        "probe",
        1,
        1,
    )


def test_source_selection_and_filters_do_not_mix_linked_telemetry(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for source, expected in (("auto", 1), ("t3", 1), ("native", 1), ("all", 2)):
        report = json.loads(_cli(store, capsys, "carry-cost", "--source", source))
        assert report["summary"][0]["measuredResults"] == expected
    report = json.loads(
        _cli(
            store,
            capsys,
            "review-amp",
            "--project",
            "sample-project",
            "--harness",
            "codex",
            "--model",
            "reviewer-v1",
            "--limit",
            "1",
        )
    )
    assert report["dyads"][0]["implementerModel"] == "implementer-v1"
    assert not json.loads(_cli(store, capsys, "worktrees", "--project", "other"))[
        "classifications"
    ]


def test_forensics_links_native_id_and_cites_the_retry_dependency(
    store: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = json.loads(_cli(store, capsys, "forensics", "native-session"))
    assert report["threadId"] == "main"
    assert {row["threadId"] for row in report["linkedThreads"]} == {
        "native-main",
        "main",
    }
    assert report["graphCoverage"][0]["delegation_edge"] > 0
    episode = next(
        row for row in report["episodes"] if row["mode"] == "identical_error_retry"
    )
    assert (episode["causeDomain"], episode["evidenceLevel"]) == ("unattributed", "E2")
    assert [ref["spanId"] for ref in episode["evidenceRefs"]] == ["main-90", "main-100"]
    assert 5 <= len(episode["backwardSlice"]) <= 15
    assert {
        "fromSpanId": "main-90",
        "toSpanId": "main-100",
        "kind": "retry_edge",
    } in report["dependencyEdges"]
