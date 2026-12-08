import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from workflow_audit_contracts import AuditFinding, GraphIR, OrchestrationTree

from workflow_audit.cli import main

ROOT = Path(__file__).resolve().parents[3]
NOW = time.time_ns() // 1_000_000 - 60_000
SOURCE = "example-source"
HARNESS = "example-harness"


@pytest.fixture
def database(tmp_path: Path):
    path = tmp_path / "ingest.sqlite"
    schema = (
        (ROOT / "docs" / "STORE_SCHEMA.md")
        .read_text()
        .split("```sql\n")[1]
        .split("```")[0]
    )
    with closing(sqlite3.connect(path)) as db:
        db.executescript(schema)
        db.execute("INSERT INTO schema_meta VALUES ('schema_version', '1')")
        yield db


def _thread(db: sqlite3.Connection, thread_id: str, parent: str | None = None) -> None:
    summary = {
        "schemaVersion": 1,
        "threadId": thread_id,
        "sourceId": SOURCE,
        "harness": HARNESS,
        "startedAtMs": NOW,
        "spanCount": 0,
    }
    db.execute(
        """INSERT INTO threads (thread_id, source_id, harness, started_at_ms, updated_at_ms,
                                parent_thread_id, project_key, worktree_flag, summary_json)
           VALUES (?, ?, ?, ?, ?, ?, 'example-project', 1, ?)""",
        (thread_id, SOURCE, HARNESS, NOW, NOW, parent, json.dumps(summary)),
    )


def _span(db: sqlite3.Connection, wire: dict[str, object], **columns: object) -> None:
    fields = {
        "span_id": wire["id"],
        "thread_id": wire["threadId"],
        "source_id": wire["sourceId"],
        "harness": HARNESS,
        "kind": wire["kind"],
        "started_at_ms": wire["startedAtMs"],
        "span_json": json.dumps(wire),
        **columns,
    }
    placeholders = ", ".join("?" for _ in fields)
    db.execute(
        f"INSERT INTO spans ({', '.join(fields)}) VALUES ({placeholders})",
        tuple(fields.values()),
    )


def _wire(
    thread_id: str,
    offset: int,
    kind: str,
    metadata: dict[str, object] | None = None,
    **fields: object,
) -> dict[str, object]:
    id_ = f"{thread_id}-{offset}"
    return {
        "schemaVersion": 1,
        "id": id_,
        "threadId": thread_id,
        "sourceId": SOURCE,
        "kind": kind,
        "startedAtMs": NOW + offset,
        "evidence": [
            {"kind": "trace", "id": id_, "locator": id_, "detail": json.dumps(metadata)}
        ],
        **fields,
    }


def _run(path: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> dict:
    overlay = [] if "--overlay" in extra else ["--overlay", str(path / "empty-overlay")]
    assert (
        main(["run", "--data-dir", str(path), "--format", "json", *overlay, *extra])
        == 0
    )
    return json.loads(capsys.readouterr().out)


def test_thread_run_persists_evidence_and_connected_loops(
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    thread = "example-single"
    _thread(database, thread)
    _span(
        database,
        _wire(thread, 1, "llm", turnId="first"),
        input_tokens=100,
        cache_read_tokens=900,
        context_total_tokens=2_000,
    )
    _span(
        database,
        _wire(
            thread,
            2,
            "llm",
            turnId="second",
            requestedModel="model-a",
            executedModel="界" * 100,
        ),
        input_tokens=950,
        cache_read_tokens=50,
        context_total_tokens=19_000,
    )
    calls = [
        ("read", "a", None),
        ("write", "a", None),
        ("read", "a", None),
        ("read", "a", None),
        ("search", "b", "broken"),
        ("read", "a", None),
        ("search", "b", "broken"),
    ]
    for offset, (tool, args, error) in enumerate(calls, 3):
        _span(
            database,
            _wire(thread, offset, "tool"),
            tool_name=tool,
            tool_args_hash=args,
            error_hash=error,
            output_tokens=20,
        )
    _span(database, _wire(thread, 10, "interrupt"))
    database.execute(
        "INSERT INTO guard_events VALUES (?, ?, ?, ?, ?, ?, ?, '{}')",
        ("example-guard", NOW, "ACT", "stop", "thread", thread, "budget"),
    )
    database.execute(
        "INSERT INTO git_commits VALUES (?, ?, ?, ?, 1, 1)",
        ("example-project", "a" * 40, "example-branch", NOW),
    )
    database.commit()
    ingest = tmp_path / "ingest.sqlite"
    before = ingest.read_bytes()
    assert (
        main(
            [
                "thread",
                thread,
                "--mermaid",
                "--data-dir",
                str(tmp_path),
                "--overlay",
                str(tmp_path / "empty-overlay"),
            ]
        )
        == 0
    )
    direct_mermaid = capsys.readouterr().out.rstrip("\n")
    assert not (tmp_path / "audit.sqlite").exists()
    report = _run(tmp_path, capsys)
    findings = [AuditFinding.from_wire(row) for row in report["findings"]]
    repeated = [item for item in findings if item.rule_id == "duplicate-fetch"]
    assert [ref.evidence_id for ref in repeated[0].evidence_refs] == [
        f"{thread}-5",
        f"{thread}-6",
    ]
    assert {item.rule_id for item in findings} >= {
        "cache-bust",
        "context-bloat",
        "tool-cycle",
        "error-stagnation",
        "model-mismatch",
        "user-friction",
        "guard-hit",
        "git-revert",
    }
    with closing(sqlite3.connect(tmp_path / "audit.sqlite")) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        graph, mermaid = db.execute(
            "SELECT graph_json, mermaid_compact FROM graphs"
        ).fetchone()
        ir = GraphIR.from_wire(json.loads(graph))
        clusters = [node for node in ir.nodes if node.kind == "loop_cluster"]
        assert len(clusters) == 1
        assert (
            clusters[0].member_ids and f"span:{thread}-2" not in clusters[0].member_ids
        )
        assert db.execute("SELECT loop_count FROM thread_scores").fetchone() == (1,)
    assert (
        main(
            [
                "thread",
                thread,
                "--mermaid",
                "--data-dir",
                str(tmp_path),
                "--overlay",
                str(tmp_path / "empty-overlay"),
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.rstrip("\n") == mermaid
    assert mermaid.startswith("flowchart TD\n") and "-->" in mermaid
    assert len(mermaid.encode()) < 300
    assert direct_mermaid.startswith("flowchart TD\n") and "-->" in direct_mermaid
    assert ingest.read_bytes() == before


def test_governance_preserves_dissent_and_rejects_stale_base(
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = json.loads(
        (
            ROOT / "packages" / "contracts" / "fixtures" / "orchestration.json"
        ).read_text()
    )
    root = "example-parent"
    for member in fixture["OrchestrationTree"][0]["threads"]:
        child = member["threadId"]
        _thread(database, child, root if child != root else None)
    for position, span in enumerate(fixture["NormalizedSpan"], 1):
        span["startedAtMs"] = NOW + position
        if span["threadId"].startswith("example-seat"):
            whose = span["threadId"][-1]
            span["evidence"].append(
                {
                    "kind": "trace",
                    "id": f"seat-{whose}",
                    "locator": "review",
                    "detail": json.dumps(
                        {
                            "seat": whose,
                            "verdict": "STOP" if whose == "a" else "LOCAL FIXES",
                        }
                    ),
                }
            )
        _span(database, span, context_total_tokens=200_000)
    _span(
        database,
        _wire(
            root,
            6,
            "review_interview",
            {
                "question": "Preserve the accepted input?",
                "userDecision": "Yes",
                "followUpTask": "Repeat the probe after a fix.",
            },
        ),
    )
    _span(
        database, _wire(root, 7, "technical_stop", {"reason": "CI access unavailable"})
    )
    for offset in range(8, 11):
        _span(
            database,
            _wire(root, offset, "correction_attempt", {"check": "example-check"}),
        )
    database.execute(
        "INSERT INTO context_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')",
        (
            "example-handoff",
            "context_handoff",
            root,
            "example-builder",
            "summary",
            "completed",
            NOW,
            20_000,
            10_000,
        ),
    )
    database.commit()
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    (overlay / "config.toml").write_text(
        "[rules]\ndelegation_fan_out = 2\nworktrees_per_project = 2\norchestrator_turns = 1\n",
    )
    _span(database, _wire(root, 11, "turn", turnId="turn-a"))
    _span(database, _wire(root, 12, "turn", turnId="turn-b"))
    database.commit()
    report = _run(tmp_path, capsys, "--overlay", str(overlay))
    rules = {row["ruleId"]: row for row in report["findings"]}
    assert "despite green CI" in rules["targeted-probe-failed"]["message"]
    assert "strictest is STOP" in rules["seat-dissent"]["message"]
    assert set(rules) >= {
        "decision-stop",
        "technical-stop",
        "delegation-fan-out",
        "context-limit",
        "orchestrator-turn-limit",
        "handoff-effectiveness",
        "worktree-proliferation",
        "correction-attempt-limit",
    }
    with closing(sqlite3.connect(tmp_path / "audit.sqlite")) as db:
        raw = db.execute(
            "SELECT graph_json FROM graphs WHERE kind = 'orchestration_tree'"
        ).fetchone()
        tree = OrchestrationTree.from_wire(json.loads(raw[0]))
    assert tree.reviews and tree.reviews[0].verdict == "STOP"
    assert {ref.evidence_id for ref in tree.reviews[0].evidence_refs} >= {
        "ci",
        "probe",
        "inference",
    }
    assert (
        tree.technical_stops
        and tree.technical_stops[0].reason == "CI access unavailable"
    )
    assert any(node.kind == "review_interview" for node in tree.graph.nodes)
    revision = dict(fixture["NormalizedSpan"][0]["revision"], baseSha="4" * 40)
    _span(database, _wire(root, 13, "revision", revision=revision))
    database.commit()
    rerun = _run(tmp_path, capsys, "--overlay", str(overlay))
    rules = {row["ruleId"] for row in rerun["findings"]}
    assert "stale-review-evidence" in rules and "seat-dissent" not in rules


def test_startup_uses_cli_overlay_and_reports_unobserved_mcp_schemas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    overlay = tmp_path / "overlay"
    (overlay / "profiles").mkdir(parents=True)
    (overlay / "config.toml").write_text(
        'profile = "example"\n[startup.example-harness]\n'
        'instruction_paths = ["instructions.md"]\nskill_paths = ["skill"]\n'
        'mcp_paths = ["servers.toml", "listing.json"]\nbudget_chars = 12\n'
        "[sources.example-source]\n"
        'adapter = "t3_sqlite"\n',
    )
    (overlay / "profiles" / "example.toml").write_text(
        'schemaVersion = 1\nprofileId = "example"\nprofileVersion = 2\n'
        '[reviewRegime]\nregimeId = "historical"\nregimeVersion = 1\nkind = "score_thresholds"\n'
        "cleanMinScore = 9\nlocalFixesMinScore = 7\nrequiresR2 = true\n"
        "[boundedCorrections]\nmaxBatches = 1\nmaxAttemptsPerCheck = 2\n"
        '[[harnessBudgets]]\nharness = "example-harness"\nmaxToolSchemaTokens = 2\n',
    )
    (overlay / "instructions.md").write_text("Inspect!", encoding="utf-8")
    (overlay / "skill").mkdir()
    (overlay / "skill" / "SKILL.md").write_text("---\nname: read\n---\nBody ignored.\n")
    (overlay / "servers.toml").write_text(
        '[mcp_servers.reader]\ncommand = "example"\n'
        '[mcp_servers.unknown]\ncommand = "example"\n[mcp_servers.off]\nenabled = false\n',
    )
    (overlay / "listing.json").write_text(
        json.dumps(
            {
                "server": "reader",
                "result": {
                    "tools": [{"name": "read", "inputSchema": {"type": "object"}}]
                },
            }
        )
    )
    monkeypatch.setenv("WORKFLOW_AUDIT_OVERLAY_DIR", str(tmp_path / "missing"))
    assert main(["startup", "--overlay", str(overlay), "--format", "json"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["startupAudits"]
    assert (
        row["instructionChars"],
        row["skillFrontmatterChars"],
        row["mcpToolCount"],
    ) == (8, 11, 1)
    assert row["overBudget"] and set(row["detail"]["exceeded"]) == {
        "startupChars",
        "toolSchemaTokens",
    }
    assert row["detail"]["mcpInventoryComplete"] is False
    assert row["detail"]["mcpServers"][-1]["toolCount"] is None
