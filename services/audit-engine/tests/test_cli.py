import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from workflow_audit_contracts import AuditFinding, GraphIR, OrchestrationTree

from workflow_audit.cli import main
from workflow_audit.graphs import compact_mermaid

ROOT = Path(__file__).resolve().parents[3]
NOW = time.time_ns() // 1_000_000 - 60_000
SOURCE = "example-source"
HARNESS = "example-harness"


@pytest.fixture
def database(tmp_path: Path) -> Iterator[sqlite3.Connection]:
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


def _run(
    path: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> dict[str, object]:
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
        harness="claude_code",
        input_tokens=100,
        cache_read_tokens=900,
        cache_write_tokens=200,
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
            evidence=[
                {"kind": kind, "id": kind, "locator": "turn-2", "model": model}
                for kind, model in (
                    ("model_request", "model-a"),
                    ("model_execution", "界" * 100),
                )
            ],
        ),
        harness="codex",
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
        ("read_file", None, None),
        ("run_command", "same-command", None),
        ("read_file", None, None),
        ("run_command", "same-command", None),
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
    _span(database, _wire(thread, 14, "interrupt"))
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
    rows = report["findings"]
    assert isinstance(rows, list)
    findings = [AuditFinding.from_wire(row) for row in rows]
    repeated = [item for item in findings if item.rule_id == "duplicate-fetch"]
    assert [ref.evidence_id for ref in repeated[0].evidence_refs] == [
        f"{thread}-5",
        f"{thread}-6",
    ]
    assert [
        [ref.evidence_id for ref in item.evidence_refs]
        for item in findings
        if item.rule_id == "tool-cycle"
    ] == [[f"{thread}-6", f"{thread}-9"]]
    assert {item.rule_id for item in findings} >= {
        "cache-bust",
        "context-bloat",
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
        assert [
            (edge.to, edge.context_delta_tokens)
            for edge in ir.edges
            if edge.context_delta_tokens is not None
        ] == [(f"span:{thread}-2", 17_000)]
        assert db.execute(
            "SELECT loop_count, total_tokens, cache_read_tokens FROM thread_scores"
        ).fetchone() == (1, 2370, 950)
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
    labels = ["界" * 22 + "ab"] * 3 + ["界" * 7 + "x" * 10]
    boundary = GraphIR.model_validate(
        {
            "schemaVersion": 1,
            "nodes": [
                {"id": node, "kind": "trigger", "label": label}
                for node, label in zip("dcba", labels, strict=True)
            ],
            "edges": [{"from": "a", "to": node} for node in "bcd"],
        }
    )
    rendered = compact_mermaid(boundary)
    assert f'n0["{"界" * 7}{"x" * 10}"]' in rendered
    assert len(rendered.encode()) == 299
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
            if whose == "a":
                span["evidence"].append(
                    {
                        **span["evidence"][0],
                        "id": "stale-probe",
                        "revision": {**span["revision"], "baseSha": "4" * 40},
                    }
                )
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
    for number, role in enumerate(("verify", "reviewer", None)):
        child = f"example-standard-{number}"
        _thread(database, child, root)
        _span(
            database,
            _wire(
                child,
                number * 10 + 1,
                "review" if number else "verification",
                {"reviewId": "unrelated"} if not number else None,
            ),
        )
        database.execute(
            "INSERT INTO delegations VALUES (?, ?, ?, NULL, ?, 'completed', ?, ?)",
            (child, root, child, role, NOW + number * 10, NOW + number * 10 + 5),
        )
    clean_revision = {
        **fixture["NormalizedSpan"][0]["revision"],
        "candidateSha": "5" * 40,
    }
    _span(
        database,
        _wire(
            root,
            40,
            "review",
            {"reviewId": "new", "seat": "a", "verdict": "CLEAN"},
            revision=clean_revision,
        ),
    )
    _span(
        database,
        _wire(
            root,
            39,
            "review",
            {"reviewId": "new", "expectedHeadSha": "1" * 40},
            revision=fixture["NormalizedSpan"][0]["revision"],
        ),
    )
    database.commit()
    report = _run(tmp_path, capsys, "--overlay", str(overlay))
    rows = report["findings"]
    assert isinstance(rows, list)
    rules = {row["ruleId"]: row for row in rows}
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
        "delegated-review-rounds",
        "review-revision-binding-missing",
    }
    assert "separate-verification" not in rules
    rounds = rules["delegated-review-rounds"]
    assert "2 delegated review rounds" in rounds["message"]
    assert "example-standard-1" in {
        item["evidenceId"] for item in rules["delegation-fan-out"]["evidenceRefs"]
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
    assert all(
        item.evidence_id != "stale-probe" for item in tree.reviews[0].evidence_refs
    )
    incomplete = next(
        review
        for review in tree.reviews
        if review.revision and review.revision.candidate_sha == "5" * 40
    )
    assert incomplete.verdict != "CLEAN" and incomplete.expected_head_sha is None
    assert (
        tree.technical_stops
        and tree.technical_stops[0].reason == "CI access unavailable"
    )
    assert any(node.kind == "review_interview" for node in tree.graph.nodes)
    revision = dict(fixture["NormalizedSpan"][0]["revision"], baseSha="4" * 40)
    _span(database, _wire(root, 13, "revision", revision=revision))
    database.commit()
    rerun = _run(tmp_path, capsys, "--overlay", str(overlay))
    rerun_rows = rerun["findings"]
    assert isinstance(rerun_rows, list)
    rules = {row["ruleId"] for row in rerun_rows}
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
        'mcp_paths = ["servers.toml", "listing.json", "second.json"]\nbudget_chars = 12\n'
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
    package = tmp_path / "package"
    package.mkdir()
    (package / "SKILL.md").write_text("---\nname: read\n---\nBody ignored.\n")
    (overlay / "skill" / "read").symlink_to(package, target_is_directory=True)
    (package / "cycle").symlink_to(overlay / "skill", target_is_directory=True)
    (overlay / "servers.toml").write_text(
        '[mcp_servers.reader]\ncommand = "example"\n'
        '[mcp_servers.unknown]\ncommand = "example"\n[mcp_servers.off]\nenabled = false\n',
    )
    (overlay / "listing.json").write_text(
        json.dumps(
            {
                "server": "reader",
                "result": {
                    "tools": [{"name": "read", "inputSchema": {"type": "object"}}],
                    "nextCursor": "cursor",
                },
            }
        )
    )
    (overlay / "second.json").write_text(
        json.dumps({"server": "reader", "tools": [{"name": "list", "inputSchema": {}}]})
    )
    monkeypatch.setenv("WORKFLOW_AUDIT_OVERLAY_DIR", str(tmp_path / "missing"))
    assert main(["startup", "--overlay", str(overlay), "--format", "json"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["startupAudits"]
    assert (
        row["instructionChars"],
        row["skillFrontmatterChars"],
        row["mcpToolCount"],
    ) == (8, 11, 2)
    assert row["overBudget"] and set(row["detail"]["exceeded"]) == {
        "startupChars",
        "toolSchemaTokens",
    }
    assert row["detail"]["mcpInventoryComplete"] is False
    assert row["detail"]["mcpServers"][-1]["toolCount"] is None
    (overlay / "servers.toml").write_text('[mcp_servers.reader]\ncommand = "example"\n')
    assert main(["startup", "--overlay", str(overlay), "--format", "json"]) == 0
    (row,) = json.loads(capsys.readouterr().out)["startupAudits"]
    assert row["detail"]["mcpInventoryComplete"] is False
