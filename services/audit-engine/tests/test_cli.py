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
from workflow_audit.ingest import read_snapshot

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


def test_claude_prompt_tokens_use_the_input_cache_flag(
    tmp_path: Path, database: sqlite3.Connection
) -> None:
    thread = "example-claude"
    _thread(database, thread)
    for offset, locator, detail, flag in (
        (1, "t3:provider_turn:fast", {}, {"inputIncludesCache": True}),
        (2, "t3:provider_turn:full", {"detail": "{}"}, {"inputIncludesCache": True}),
        (3, "t3:provider_turn:legacy", {}, {}),
        (4, "claude:example:4", {}, {}),
        (5, "t3:provider_turn:explicit", {}, {"inputIncludesCache": False}),
    ):
        wire = _wire(
            thread,
            offset,
            "llm",
            tokenUsage={
                "inputTokens": 12,
                "cacheReadTokens": 7,
                "cacheWriteTokens": 3,
                **flag,
            },
            evidence=[{"kind": "trace", "id": locator, "locator": locator, **detail}],
        )
        _span(
            database,
            wire,
            harness="claude_code",
            input_tokens=12,
            cache_read_tokens=7,
            cache_write_tokens=3,
        )
    database.commit()
    snapshot = read_snapshot(tmp_path / "ingest.sqlite", NOW, NOW + 100)
    assert [span.prompt_tokens() for span in snapshot.spans[thread]] == [
        12,
        12,
        12,
        22,
        22,
    ]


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
        """INSERT INTO git_commits
           (repo_key, commit_sha, branch, committed_at_ms, is_mainline, is_revert)
           VALUES (?, ?, ?, ?, 1, 1)""",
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
    run_id = str(report["runId"])
    summary = _query(tmp_path, capsys, "summary", "--run-id", run_id)
    assert summary["threadCount"] == 1
    assert any(
        row["ruleId"] == "error-stagnation"
        for row in summary["findingsByRuleAndSeverity"]
    )
    (outlier,) = _query(
        tmp_path, capsys, "outliers", "--harness", HARNESS, "--limit", "1"
    )["outliers"]
    assert (outlier["threadId"], outlier["cacheReadTokens"]) == (thread, 950)
    (matching,) = _query(
        tmp_path,
        capsys,
        "findings",
        "--rule",
        "tool-cycle",
        "--thread",
        thread,
        "--tier",
        "0",
    )["findings"]
    assert AuditFinding.from_wire(matching["finding"]).thread_id == thread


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


def _query(
    path: Path, capsys: pytest.CaptureFixture[str], command: str, *args: str
) -> dict:
    assert (
        main(
            [
                command,
                "--data-dir",
                str(path),
                "--overlay",
                str(path / "overlay"),
                "--format",
                "json",
                *args,
            ]
        )
        == 0
    )
    return json.loads(capsys.readouterr().out)


def _executable(path: Path, script: str) -> None:
    path.write_text("#!/usr/bin/env python3\n" + script)
    path.chmod(0o755)


@pytest.fixture
def runner_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import os

    binaries = tmp_path / "bin"
    binaries.mkdir()
    monkeypatch.setenv("PATH", str(binaries) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("HOME", str(tmp_path))
    for directory in (".claude", ".codex", ".gemini/antigravity-cli"):
        (tmp_path / directory).mkdir(parents=True)
    _executable(
        binaries / "bwrap",
        """import os, sys
from pathlib import Path
assert sys.argv[sys.argv.index('--ro-bind') + 1:][:2] == ['/', '/']
assert '--unshare-pid' in sys.argv
assert not os.listdir('.')
args = sys.argv[sys.argv.index('--') + 1:]
credentials = {"agy": ".gemini/antigravity-cli", "claude": ".claude", "codex": ".codex"}
expected = [os.environ["TMPDIR"]]
if directory := credentials.get(Path(args[0]).name):
    expected.append(str(Path.home() / directory))
assert [sys.argv[i + 1:i + 3] for i, flag in enumerate(sys.argv) if flag == "--bind"] == [
    [path, path] for path in expected
]
os.execv(args[0], args)
""",
    )
    return binaries


@pytest.mark.parametrize("runner", ["acp_stdio", "agy_cli"])
def test_acp_denies_tools_and_remembers_empty_diagnoses(
    runner: str,
    tmp_path: Path,
    database: sqlite3.Connection,
    runner_bin: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _thread(database, "acp-thread")
    _span(database, _wire("acp-thread", 1, "llm"), input_tokens=1337)
    database.commit()
    _run(tmp_path, capsys)
    binary = runner_bin / ("agy" if runner == "agy_cli" else "audit-test-acp")
    _executable(
        binary,
        """import json, os, sys

def recv():
    return json.loads(sys.stdin.readline())

def send(**fields):
    print(json.dumps(dict(jsonrpc="2.0", **fields)), flush=True)

request = recv()
assert request["method"] == "initialize"
assert request["params"]["protocolVersion"] == 1
assert not request["params"]["clientCapabilities"]
send(id=request["id"], result={"protocolVersion": 1})
request = recv()
assert request["method"] == "session/new"
assert request["params"] == {"cwd": os.getcwd(), "mcpServers": []}
send(id=request["id"], result={"sessionId": "audit", "models": {"currentModelId": "default"}})
request = recv()
assert request["method"] == "session/set_model"
assert request["params"]["modelId"] == "cli-model"
send(id=request["id"], result={})
request = recv()
assert request["method"] == "session/prompt"
send(id=20, method="session/request_permission", params={"sessionId": "audit", "options": [
    {"kind": "allow_once", "optionId": "allow"}, {"kind": "reject_once", "optionId": "deny"},
]})
assert recv()["result"]["outcome"]["optionId"] == "deny"
send(id=21, method="fs/write_text_file", params={"sessionId": "audit", "path": "target"})
assert recv()["error"]["code"] == -32601
packet = json.loads(request["params"]["prompt"][0]["text"].split("\\nEvidence packet: ")[-1])
findings = [] if os.getenv("AUDIT_TEST_EMPTY") else [
    {"rule": "observed-input", "severity": "info",
     "message": f"Observed {packet['tokenColumns']['input']} input tokens.",
     "evidenceIds": [packet["spanHighlights"][0]["spanId"]]}
]
text = json.dumps({"findings": findings})
for chunk in (text[:5], text[5:]):
    send(method="session/update", params={"sessionId": "audit", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk},
    }})
send(id=request["id"], result={"stopReason": "end_turn"})
""",
    )
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    (overlay / "config.toml").write_text(
        '[llm]\nrunner = "claude_cli"\nmodel = "global"\nmax_pruned_chars = 600\n'
        f'[llm.tasks.deep_diagnosis]\nrunner = "{runner}"\ncommand = "audit-test-acp"\n'
        'model = "task-model"\ntimeout_seconds = 5\n'
    )
    args = (
        "--thread",
        "acp-thread",
        "--task",
        "deep_diagnosis",
        "--model",
        "cli-model",
    )
    audit = tmp_path / "audit.sqlite"
    before = audit.read_bytes()
    preview = _query(
        tmp_path, capsys, "diagnose", *args, "--dry-run", "--max-pruned-chars", "300"
    )
    assert (preview["runner"], preview["model"], preview["maxPrunedChars"]) == (
        runner,
        "cli-model",
        300,
    )
    assert preview["threads"][0]["evidencePacket"]["threadId"] == "acp-thread"
    assert audit.read_bytes() == before

    result = _query(tmp_path, capsys, "diagnose", *args)
    (wire,) = result["threads"][0]["findings"]
    finding = AuditFinding.from_wire(wire)
    assert finding.message == "Observed 1337 input tokens."
    assert finding.evidence_refs[0].evidence_id == "acp-thread-1"
    (stored,) = _query(tmp_path, capsys, "findings", "--tier", "2")["findings"]
    assert stored["finding"]["id"] == finding.id
    monkeypatch.setenv("AUDIT_TEST_EMPTY", "1")
    assert (
        _query(tmp_path, capsys, "diagnose", *args, "--force")["threads"][0]["findings"]
        == []
    )
    assert _query(tmp_path, capsys, "findings", "--tier", "2")["findings"] == []
    binary.unlink()
    assert _query(tmp_path, capsys, "diagnose", *args)["threads"] == [
        {"threadId": "acp-thread", "status": "skipped"}
    ]


@pytest.mark.parametrize(
    ("runner", "binary"), [("claude_cli", "claude"), ("codex_cli", "codex")]
)
def test_headless_cli_requires_grounded_output(
    runner: str,
    binary: str,
    tmp_path: Path,
    database: sqlite3.Connection,
    runner_bin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _thread(database, "cli-thread")
    database.commit()
    _run(tmp_path, capsys)
    _executable(
        runner_bin / binary,
        """import json, sys
from pathlib import Path
flags = sys.argv[1:]
assert flags[flags.index("--model") + 1] == "example-model"
packet = json.loads(sys.stdin.read().split("\\nEvidence packet: ")[-1])
payload = {"findings": [{"rule": "context", "severity": "info", "message": packet["threadId"],
                         "evidenceIds": ["missing-span"]}]}
if Path(sys.argv[0]).name == "codex":
    assert flags[flags.index("--sandbox") + 1] == "read-only"
    assert Path(flags[flags.index("--output-schema") + 1]).is_file()
    Path(flags[flags.index("--output-last-message") + 1]).write_text(json.dumps(payload))
else:
    assert flags[flags.index("--tools") + 1] == ""
    print(json.dumps({"structured_output": payload}))
""",
    )
    with pytest.raises(SystemExit) as failure:
        _query(
            tmp_path,
            capsys,
            "diagnose",
            "--thread",
            "cli-thread",
            "--runner",
            runner,
            "--model",
            "example-model",
        )
    assert failure.value.code == 1
    assert "evidence ID absent from the packet" in capsys.readouterr().err
    assert (
        _query(tmp_path, capsys, "findings", "--thread", "cli-thread", "--tier", "1")[
            "findings"
        ]
        == []
    )
