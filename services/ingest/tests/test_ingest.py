import hashlib
import json
import shutil
import sqlite3
import subprocess
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

import pytest
from workflow_audit_contracts import (
    NormalizedSpan,
    SkillArtifactManifest,
    ThreadSummary,
)

AT = "2026-02-01T10:00:00.001Z"
LATER = "2026-02-01T10:00:01.001Z"
CANARY = "fixture-content-must-stay-in-source"


def _run(overlay: Path, data: Path, *flags: str, ok: bool = True) -> None:
    result = subprocess.run(
        [
            "workflow-ingest",
            "run",
            "--overlay",
            str(overlay),
            "--data-dir",
            str(data),
            *flags,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is ok, result.stderr


def _write(path: Path, *records: Mapping[str, object], append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w") as stream:
        for record in records:
            stream.write(json.dumps(dict(record)) + "\n")


def _rows(data: Path, query: str) -> list[tuple]:
    with closing(
        sqlite3.connect((data / "ingest.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        return db.execute(query).fetchall()


def test_t3_retries_after_output_failure_and_observes_timestamp_ties(
    tmp_path: Path,
) -> None:
    source, data = tmp_path / "source.sqlite", tmp_path / "data"
    (tmp_path / "config.toml").write_text(
        '[sources.t3]\nadapter="t3_sqlite"\npath="source.sqlite"'
    )
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript("""
            CREATE TABLE orchestration_events (
                sequence INTEGER PRIMARY KEY, event_type TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT, title TEXT, default_provider TEXT, created_at TEXT, updated_at TEXT,
                archived_at TEXT, deleted_at TEXT, project_id TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_provider_turns (
                provider_turn_id TEXT, thread_id TEXT, started_at TEXT, completed_at TEXT,
                provider_thread_id TEXT, run_attempt_id TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_subagents (
                subagent_id TEXT, thread_id TEXT, child_thread_id TEXT, origin TEXT,
                status TEXT, started_at TEXT, completed_at TEXT, updated_at TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_context_transfers (
                context_transfer_id TEXT, source_thread_id TEXT, target_thread_id TEXT, type TEXT,
                status TEXT, source_provider TEXT, target_provider TEXT, updated_at TEXT, payload_json TEXT
            );
        """)
        db.execute(
            "INSERT INTO orchestration_events VALUES (42, 'thread.updated', ?)",
            (CANARY,),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_threads VALUES
               ('root', 'Fixture', 'codex', ?, ?, NULL, NULL, 'project', '{}'),
               ('child', NULL, 'hermes', ?, ?, NULL, NULL, NULL, '{}')""",
            (AT, AT, AT, AT),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_provider_turns
               VALUES ('turn', 'root', ?, ?, NULL, NULL, ?)""",
            (
                AT,
                LATER,
                json.dumps({"model": "actual", "turnTokenUsage": {"inputTokens": 10}}),
            ),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_provider_turns
               VALUES ('newer', 'root', ?, ?, NULL, NULL, '{}')""",
            (LATER, "2026-02-01T10:00:02.001Z"),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_subagents VALUES
                      ('delegate', 'root', 'child', 'app_owned', 'completed', ?, ?, ?, '{}')""",
            (AT, LATER, LATER),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_context_transfers VALUES
                      ('transfer', 'root', 'child', 'fork', 'completed', 'codex', 'hermes', ?, ?)""",
            (LATER, json.dumps({"contextBeforeTokens": 17, "text": CANARY})),
        )
    before = source.read_bytes()
    _run(tmp_path, data)
    assert source.read_bytes() == before
    assert _rows(
        data, "SELECT parent_thread_id FROM threads WHERE thread_id='child'"
    ) == [("root",)]
    assert _rows(data, "SELECT context_before_tokens FROM context_events") == [(17,)]
    saved = _rows(data, "SELECT cursor_value FROM watermarks")
    assert json.loads(saved[0][0])["cursor"]["sequence"] == 42

    with closing(sqlite3.connect(source)) as db, db:
        db.execute(
            "INSERT INTO orchestration_events VALUES (43, 'provider-turn.updated', ?)",
            (json.dumps({"providerTurn": {"id": "turn", "text": CANARY}}),),
        )
        db.execute(
            "UPDATE orchestration_v2_projection_threads SET title='Updated' WHERE thread_id='root'"
        )
        db.execute(
            "UPDATE orchestration_v2_projection_provider_turns SET payload_json=? WHERE provider_turn_id='turn'",
            (
                json.dumps(
                    {
                        "model": "actual",
                        "turnTokenUsage": {"inputTokens": 12},
                        "text": CANARY,
                    }
                ),
            ),
        )
    with closing(sqlite3.connect(data / "ingest.sqlite")) as db, db:
        db.execute("""CREATE TRIGGER reject_span BEFORE UPDATE ON spans
                      BEGIN SELECT RAISE(ABORT, 'fixture output failure'); END""")
    _run(tmp_path, data, ok=False)
    assert _rows(data, "SELECT cursor_value FROM watermarks") == saved
    assert _rows(
        data, "SELECT input_tokens FROM spans WHERE input_tokens IS NOT NULL"
    ) == [(10,)]

    with closing(sqlite3.connect(data / "ingest.sqlite")) as db, db:
        db.execute("DROP TRIGGER reject_span")
    _run(tmp_path, data)
    [(span_wire,)] = _rows(
        data, "SELECT span_json FROM spans WHERE input_tokens IS NOT NULL"
    )
    span = NormalizedSpan.from_wire(json.loads(span_wire))
    assert span.executed_model == "actual" and span.requested_model is None
    assert span.token_usage and span.token_usage.input_tokens == 12
    assert _rows(data, "SELECT title FROM threads WHERE thread_id='root'") == [
        ("Updated",)
    ]
    assert CANARY not in span_wire
    watermark = _rows(data, "SELECT cursor_value, updated_at_ms FROM watermarks")
    _run(tmp_path, data)
    assert (
        _rows(data, "SELECT cursor_value, updated_at_ms FROM watermarks") == watermark
    )


def test_jsonl_ledgers_resume_and_recover_compacted_steps(tmp_path: Path) -> None:
    if shutil.which("zstd") is None:
        pytest.fail("The Codex archive fixture requires zstd")
    data = tmp_path / "data"
    (tmp_path / "config.toml").write_text("""
        [sources.claude]
        adapter="claude_jsonl"
        path="claude"
        [sources.codex]
        adapter="codex_jsonl"
        path="codex"
        [sources.gravity]
        adapter="antigravity_jsonl"
        path="gravity"
    """)
    claude = tmp_path / "claude/project/fixture.jsonl"
    message = {"id": "message", "model": "actual", "usage": {"input_tokens": 13}}
    first = {
        "timestamp": AT,
        "type": "assistant",
        "sessionId": "c",
        "requestId": "a",
        "message": message,
    }
    _write(claude, first)
    _write(claude.with_name("api-request-blob.jsonl"), first)

    envelope = {
        "timestamp": AT,
        "type": "session_meta",
        "payload": {"id": "x", "base_instructions": CANARY},
    }
    ledger = {
        "timestamp": AT,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {"input_tokens": 18},
                "total_token_usage": {"input_tokens": 65},
            },
        },
    }
    other = {
        "timestamp": AT,
        "type": "token_usage_record",
        "payload": {"usage": {"input_tokens": 90}},
    }
    live = tmp_path / "codex/sessions/2026/02/fixture.jsonl"
    _write(live, envelope, ledger, ledger, other)
    archive = tmp_path / "codex/archived_sessions/fixture.jsonl.zst"
    archive.parent.mkdir(parents=True)
    anti = (
        tmp_path / "gravity/brain/thread/.system_generated/logs/transcript_full.jsonl"
    )
    step = {
        "step_index": 1,
        "created_at": AT,
        "source": "MODEL",
        "input_tokens": 40,
        "model": "model",
        "tool_calls": [
            {"name": "tool", "args": {"Content": CANARY, "CommandLine": CANARY}}
        ],
    }
    second_step = step | {"input_tokens": 41}
    _write(anti, step, second_step)

    _run(tmp_path, data)
    _write(
        claude,
        first | {"message": message | {"usage": {"input_tokens": 200}}},
        first | {"requestId": "b"},
        append=True,
    )
    subprocess.run(["zstd", "-q", str(live), "-o", str(archive)], check=True)
    live.unlink()
    _write(anti, second_step)
    _run(tmp_path, data)

    totals = [("claude", 2, 26), ("codex", 2, 36), ("gravity", 2, 81)]
    query = "SELECT source_id, COUNT(*), SUM(input_tokens) FROM spans WHERE kind='llm' GROUP BY source_id"
    assert _rows(data, query) == totals
    [snapshot] = list((data / "archives/antigravity").rglob("*.json"))
    assert CANARY not in snapshot.read_text()
    assert CANARY.encode() not in (data / "ingest.sqlite").read_bytes()
    anti.unlink()
    (data / "ingest.sqlite").unlink()
    _run(tmp_path, data, "--backfill")
    assert _rows(data, query) == totals
    for (wire,) in _rows(data, "SELECT summary_json FROM threads"):
        assert ThreadSummary.from_wire(json.loads(wire)).span_count >= 2


def test_git_artifacts_guard_and_config_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    artifact = repo / "rules.md"
    artifact.write_text(CANARY)

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE
        ).strip()

    git("init", "--initial-branch=main")
    git("add", "rules.md")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "Add rules",
    )
    sha = git("rev-parse", "HEAD")
    (tmp_path / "config.toml").write_text("""
        data_dir = "overlay-data"
        [sources.repo]
        adapter="git_repos"
        path="repo"
        [sources.guard]
        adapter="guard_log"
        path="guard.log"
        [sources.artifacts]
        adapter="artifact_manifest"
        [sources.artifacts.artifacts.rules]
        path="repo/rules.md"
        kind="instructions"
    """)
    guard = tmp_path / "guard.log"
    guard.write_text(
        f'{AT} DRY {{"level":"warn","scope":"thread","ctx":42,"title":"{CANARY}"}}\n'
        f'{LATER} ACT {{"level":"stop","scope":"global","what":"burn","value":12}}\n'
        f"{LATER} ignored\n"
    )
    monkeypatch.setenv("WORKFLOW_AUDIT_OVERLAY_DIR", str(tmp_path / "ignored"))
    monkeypatch.setenv("WORKFLOW_AUDIT_DATA_DIR", str(tmp_path / "env-data"))
    data = tmp_path / "data"
    _run(tmp_path, data, "--since", LATER, "--source", "guard")
    assert _rows(data, "SELECT mode FROM guard_events") == [("ACT",)]
    assert _rows(data, "SELECT * FROM watermarks") == []
    _run(tmp_path, data)
    _run(tmp_path, data, "--backfill")
    assert _rows(
        data, "SELECT mode, scope FROM guard_events ORDER BY occurred_at_ms"
    ) == [("DRY", "thread"), ("ACT", "global")]
    assert _rows(data, "SELECT commit_sha, is_mainline FROM git_commits") == [(sha, 1)]
    [(wire,)] = _rows(data, "SELECT manifest_json FROM artifact_manifests")
    manifest = SkillArtifactManifest.from_wire(json.loads(wire))
    assert manifest.artifacts[0].git_sha == sha
    assert (
        manifest.artifacts[0].sha256
        == hashlib.sha256(artifact.read_bytes()).hexdigest()
    )
    assert manifest.artifacts[0].path == "repo/rules.md"
    assert CANARY.encode() not in (data / "ingest.sqlite").read_bytes()
    assert (
        not (tmp_path / "env-data").exists()
        and not (tmp_path / "overlay-data").exists()
    )
