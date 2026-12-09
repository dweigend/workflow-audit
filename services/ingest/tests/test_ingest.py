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
            CREATE TABLE orchestration_v2_projection_metadata (projection_name TEXT, last_sequence INTEGER);
            CREATE TABLE orchestration_v2_projection_runs (
                run_id TEXT, thread_id TEXT, provider TEXT, requested_at TEXT, completed_at TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_provider_threads (provider_thread_id TEXT, provider TEXT, thread_id TEXT);
            CREATE TABLE orchestration_v2_projection_turn_items (
                turn_item_id TEXT, thread_id TEXT, parent_item_id TEXT, provider_turn_id TEXT,
                run_id TEXT, type TEXT, status TEXT, updated_at TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_run_attempts (attempt_id TEXT, run_id TEXT);
            CREATE TABLE orchestration_v2_projection_context_handoffs (
                context_handoff_id TEXT, thread_id TEXT, to_provider_thread_id TEXT, strategy TEXT,
                status TEXT, updated_at TEXT, payload_json TEXT
            );
            INSERT INTO orchestration_v2_projection_provider_threads VALUES ('target', 'hermes', 'child');
            INSERT INTO orchestration_v2_projection_run_attempts VALUES ('attempt', 'run');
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
            CREATE TABLE projection_projects (project_id TEXT, title TEXT, workspace_root TEXT);
            INSERT INTO projection_projects VALUES ('project', 'Fixture Project', NULL);
            CREATE TABLE orchestration_v2_projection_messages (
                message_id TEXT, thread_id TEXT, role TEXT, created_at TEXT, payload_json TEXT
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
               ('root', 'Fixture', 'codex', ?, ?, NULL, NULL, 'project', '{"branch":"topic"}'),
               ('child', 'Review R3', 'hermes', ?, ?, NULL, NULL, NULL, '{}')""",
            (AT, AT, AT, LATER),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_provider_threads
               VALUES ('provider-thread', 'claudeAgent', 'root')""",
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_provider_turns
               VALUES ('turn', 'root', ?, ?, 'provider-thread', 'attempt', ?)""",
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
            """INSERT INTO orchestration_v2_projection_runs VALUES
               ('run', 'root', 'codex', ?, ?, '{"modelSelection":{"model":"requested"},"workspacePreparation":{"type":"worktree"}}')""",
            (AT, LATER),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_context_handoffs VALUES
               ('handoff', 'root', 'target', 'manual_context', 'completed', ?, '{}')""",
            (LATER,),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_subagents VALUES
                      ('delegate', 'root', 'child', 'app_owned', 'completed', ?, ?, ?, '{}')""",
            (AT, LATER, LATER),
        )
        db.executemany(
            "INSERT INTO orchestration_v2_projection_messages VALUES (?, 'child', 'assistant', ?, ?)",
            [
                ("previous", AT, json.dumps({"text": "CLEAN"})),
                (
                    "last",
                    LATER,
                    json.dumps(
                        {
                            "text": f"{'-' * 72}\n**Blocker offen:** ja\n1. {CANARY}\n2. Missing check\n8,5/10"
                        }
                    ),
                ),
            ],
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_context_transfers VALUES
                      ('transfer', 'root', 'child', 'fork', 'completed', 'codex', 'hermes', ?, ?)""",
            (LATER, json.dumps({"contextBeforeTokens": 17, "text": CANARY})),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_turn_items
               VALUES ('tool', 'root', NULL, 'turn', 'run', 'command_execution', 'failed', ?, ?)""",
            (
                LATER,
                json.dumps(
                    {
                        "input": "git -C fixture worktree add topic && cat src/app.py;\ncat tests/test_app.py home/screen.ts",
                        "output": f"{CANARY}: src/app.py:12:34",
                        "exitCode": 2,
                    }
                ),
            ),
        )
        db.execute(
            """INSERT INTO orchestration_v2_projection_turn_items
               VALUES ('retry', 'root', NULL, 'turn', 'run', 'command_execution', 'failed', ?, ?)""",
            (
                LATER,
                json.dumps({"output": f"{CANARY}: lib/app.py:67:89", "exitCode": 2}),
            ),
        )
    before = source.read_bytes()
    _run(tmp_path, data)
    assert source.read_bytes() == before
    assert _rows(
        data, "SELECT parent_thread_id FROM threads WHERE thread_id='child'"
    ) == [("root",)]
    assert _rows(
        data, "SELECT branch,project_name FROM threads WHERE thread_id='root'"
    ) == [("topic", "Fixture Project")]
    assert _rows(
        data,
        "SELECT thread_id,parent_thread_id,round_index,verdict,score_10,blocker_count FROM review_outcomes",
    ) == [("child", "root", 3, "blocker", 8.5, 2)]
    from workflow_ingest._t3_rows import _review_result

    assert _review_result("**Verdict:** APPROVE\nSCORE: 9", identified=True) == (
        "clean",
        9.0,
        0,
    )
    assert _review_result(
        "STATE: red / SCORE: 7 / **Verdict:** CHANGES", identified=True
    ) == ("blocker", 7.0, None)
    assert _review_result("VERDICT: PASS_WITH_FIXES", identified=True) == (
        "blocker",
        None,
        None,
    )
    assert _review_result("Keine offenen Blocker gefunden.", identified=True) == (
        "clean",
        None,
        0,
    )
    assert _review_result("Vorlage: Blocker offen: ja/nein", identified=True) == (
        "other",
        None,
        None,
    )
    assert _rows(
        data,
        "SELECT context_before_tokens FROM context_events WHERE kind='context_transfer'",
    ) == [(17,)]
    assert _rows(
        data,
        "SELECT worktree_strategy, worktree_flag, worktree_trigger FROM threads WHERE thread_id='root'",
    ) == [("worktree", 0, "git_worktree_add")]
    external, *repo_reads = _rows(
        data, "SELECT rel_path, op, file_class FROM span_file_ops ORDER BY rel_path"
    )
    assert external[0].startswith("$external/") and external[0].endswith("/screen.ts")
    assert external[1:] == ("read", "prod")
    assert repo_reads == [
        ("src/app.py", "read", "prod"),
        ("tests/test_app.py", "read", "test"),
    ]
    assert _rows(
        data,
        """
        SELECT COUNT(*), COUNT(DISTINCT error_hash), MIN(result_chars), MIN(exit_code)
        FROM spans WHERE kind='tool'
    """,
    ) == [(2, 1, len(f"{CANARY}: src/app.py:12:34"), 2)]
    saved = _rows(data, "SELECT cursor_value FROM watermarks")
    assert json.loads(saved[0][0])["cursor"]["sequence"] == 42

    with closing(sqlite3.connect(source)) as db, db:
        db.execute(
            "INSERT INTO orchestration_events VALUES (43, 'provider-turn.updated', ?)",
            (json.dumps({"providerTurn": {"id": "turn", "text": CANARY}}),),
        )
        db.execute(
            "UPDATE orchestration_v2_projection_threads SET title='Updated' WHERE thread_id='child'"
        )
        db.execute(
            "UPDATE orchestration_v2_projection_provider_turns SET payload_json=? WHERE provider_turn_id='turn'",
            (
                json.dumps(
                    {
                        "model": "actual",
                        "turnTokenUsage": {
                            "inputTokens": 12,
                            "cachedInputTokens": 7,
                            "cacheCreationTokens": 3,
                        },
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
    assert span.executed_model == "actual"
    handoff = _rows(
        data, "SELECT target_thread_id FROM context_events WHERE kind='context_handoff'"
    )
    assert span.token_usage and span.token_usage.input_tokens == 12
    assert span.token_usage.input_includes_cache is True
    assert _rows(
        data,
        "SELECT input_includes_cache, cache_read_tokens, cache_write_tokens FROM spans "
        "WHERE input_tokens IS NOT NULL",
    ) == [(1, 7, 3)]
    assert _rows(data, "SELECT title FROM threads WHERE thread_id='child'") == [
        ("Updated",)
    ]
    assert CANARY not in span_wire
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript("""
            DELETE FROM orchestration_events;
            INSERT INTO orchestration_v2_projection_metadata VALUES ('event-log-pruned-through', 44);
            UPDATE orchestration_v2_projection_threads SET title='Pruned update' WHERE thread_id='root';
        """)
    _run(tmp_path, data)
    watermark = _rows(data, "SELECT cursor_value, updated_at_ms FROM watermarks")
    title = _rows(data, "SELECT title FROM threads WHERE thread_id='root'")
    assert (
        span.requested_model,
        handoff,
        title,
        json.loads(watermark[0][0])["cursor"]["sequence"],
    ) == ("requested", [("child",)], [("Pruned update",)], 44)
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
        [startup.antigravity]
        instruction_paths=["fixture/rules.md"]
        [startup.claude]
        instruction_paths=["fixture/AGENTS.md"]
        [on_demand_instruction_paths]
        antigravity=["fixture/optional-guide.md"]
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
    call = first | {
        "timestamp": LATER,
        "message": message
        | {
            "content": [
                {
                    "type": "tool_use",
                    "id": "call",
                    "name": "Read",
                    "input": {"file_path": "/opt/shared/guide/SKILL.md"},
                }
            ]
        },
    }
    _write(claude, first, call)
    _write(
        claude.with_name("api-request-blob.jsonl"),
        first | {"message": message | {"id": "sidecar"}},
    )
    _run(tmp_path, data, "--source", "claude", "--since", LATER)
    assert _rows(data, "SELECT parent_span_id FROM spans") == [(None,)]

    _write(
        claude,
        {
            "timestamp": LATER,
            "type": "user",
            "sessionId": "c",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "call", "content": CANARY}
                ]
            },
        },
        append=True,
    )

    _write(
        claude,
        {
            "timestamp": LATER,
            "type": "attachment",
            "sessionId": "c",
            "attachment": {
                "type": "instructions",
                "files": [{"path": "fixture/AGENTS.md"}],
            },
        },
        append=True,
    )

    envelope = {
        "timestamp": AT,
        "type": "session_meta",
        "payload": {"id": "x", "cwd": "/", "base_instructions": {"text": CANARY}},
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
    _write(
        live,
        envelope,
        ledger,
        ledger,
        other,
        {
            "timestamp": AT,
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "call_id": "cmd",
                "name": "exec_command",
            },
        },
        {
            "timestamp": LATER,
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {
                    "id": "cmd",
                    "type": "CommandExecution",
                    "status": "failed",
                    "exit_code": 2,
                    "aggregated_output": CANARY,
                    "parsed_cmd": [{"type": "read", "path": "src/app.py"}],
                },
            },
        },
    )
    _write(
        live,
        {
            "timestamp": LATER,
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {
                    "id": "nested",
                    "type": "CommandExecution",
                    "parsed_cmd": [
                        {"type": "read", "path": str(Path.home() / "private.txt")}
                    ],
                },
            },
        },
        append=True,
    )
    archive = tmp_path / "codex/archived_sessions/fixture.jsonl.zst"
    archive.parent.mkdir(parents=True)
    anti = (
        tmp_path / "gravity/brain/thread/.system_generated/logs/transcript_full.jsonl"
    )
    step = {
        "step_index": 1,
        "created_at": AT,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "input_tokens": 40,
        "cache_read_tokens": 20,
        "model": "model",
        "tool_calls": [
            {"name": "tool", "args": {"Content": CANARY, "CommandLine": CANARY}}
        ],
    }
    running = step | {"status": "RUNNING"}
    done = step | {
        "status": "DONE",
        "input_tokens": 42,
        "tool_calls": [
            {
                "name": "edit_file",
                "args": {
                    "Path": "src/app.py",
                    "Target": "before",
                    "Replacement": "after",
                },
            },
            {"name": "read_file", "args": {"Path": "skills/gravity/SKILL.md"}},
        ],
    }
    result = {
        "step_index": 2,
        "created_at": AT,
        "source": "TOOL",
        "type": "GENERIC",
        "status": "ERROR",
        "content": "short",
        "error": "Exit code 3",
    }
    system = {
        "step_index": 3,
        "created_at": AT,
        "source": "SYSTEM",
        "type": "SYSTEM_MESSAGE",
        "content": f"{CANARY} optional-guide.md",
    }
    step_output = anti.parents[1] / "steps/2/output.txt"
    step_output.parent.mkdir(parents=True)
    step_output.write_text(CANARY)
    _write(anti, running, step, result, system)

    _run(tmp_path, data)
    _write(
        claude,
        first | {"message": message | {"usage": {"input_tokens": 200}}},
        first | {"requestId": "b"},
        append=True,
    )
    subprocess.run(["zstd", "-q", str(live), "-o", str(archive)], check=True)
    live.unlink()
    _write(anti, done)
    with anti.open("ab") as stream:
        stream.write(b'{"step_index":')
    _run(tmp_path, data)
    legacy = hashlib.sha256(b'["codex:x","tool","nested"]').hexdigest()
    with closing(sqlite3.connect(data / "ingest.sqlite")) as db, db:
        db.execute(
            "UPDATE span_file_ops SET span_id=?, rel_path='home/fixture/private.txt' "
            "WHERE rel_path LIKE '$external/%/private.txt'",
            (legacy,),
        )
        db.execute(
            "UPDATE spans SET span_id=?, kind='tool' WHERE kind='tool_substep'",
            (legacy,),
        )
    _run(tmp_path, data, "--since", AT)
    assert _rows(
        data,
        """
        SELECT nested.kind, parent.tool_name
        FROM spans nested JOIN spans parent ON parent.span_id=nested.parent_span_id
        WHERE nested.source_id='codex' AND nested.tool_name='exec_command'
    """,
    ) == [("tool_substep", "exec_command")]
    assert _rows(
        data,
        """
        SELECT COUNT(*) FROM spans WHERE source_id='codex' AND kind='tool'
    """,
    ) == [(1,)]
    assert _rows(
        data,
        """
        SELECT COUNT(*) FROM span_file_ops WHERE rel_path LIKE 'home/%'
        UNION ALL
        SELECT COUNT(*) FROM span_file_ops WHERE rel_path LIKE '$external/%/private.txt'
    """,
    ) == [(0,), (1,)]

    totals = [("claude", 2, 26), ("codex", 2, 36), ("gravity", 2, 82)]
    query = "SELECT source_id, COUNT(*), SUM(input_tokens) FROM spans WHERE kind='llm' GROUP BY source_id"
    assert (
        _rows(data, query),
        _rows(
            data,
            """SELECT t.parent_span_id = p.span_id,
        json_extract(t.span_json, '$.parentSpanId') = p.span_id
        FROM spans t CROSS JOIN spans p WHERE t.source_id='claude' AND t.kind='tool'
        AND p.source_id='claude' AND p.input_tokens=13 AND p.started_at_ms<t.started_at_ms
        AND p.span_id=t.parent_span_id""",
        ),
    ) == (totals, [(1, 1)])
    assert _rows(
        data,
        """
        SELECT s.source_id, f.rel_path, f.op FROM span_file_ops f
        JOIN spans s USING (span_id) WHERE f.rel_path NOT LIKE '$external/%'
        ORDER BY s.source_id, f.rel_path
    """,
    ) == [
        ("claude", "$skills/guide/SKILL.md", "read"),
        ("codex", "src/app.py", "read"),
        ("gravity", "skills/gravity/SKILL.md", "read"),
        ("gravity", "src/app.py", "edit"),
    ]
    assert _rows(
        data,
        """
        SELECT source_id, result_chars, result_repr, exit_code, length(error_hash)
        FROM spans WHERE result_chars IS NOT NULL ORDER BY source_id
    """,
    ) == [
        ("claude", len(CANARY), "transcript", None, None),
        ("codex", len(CANARY), "structured", 2, 64),
        ("gravity", len(CANARY), "sidecar", 3, 64),
    ]
    assert _rows(
        data,
        """
        SELECT source_id, length(system_prompt_hash), skills_loaded_json, delivery_gap_flag
        FROM thread_provenance ORDER BY source_id
    """,
    ) == [
        ("claude", None, '["guide"]', 0),
        ("codex", 64, None, 0),
        ("gravity", 64, '["gravity"]', 1),
    ]
    assert _rows(
        data,
        """
        SELECT lines_added, lines_deleted, length(hunk_hash) FROM span_file_ops WHERE op='edit'
    """,
    ) == [(1, 1, 64)]
    assert _rows(
        data,
        """
        SELECT expected_instructions_json, delivered_instructions_json
        FROM thread_provenance WHERE source_id='claude'
    """,
    ) == [('["AGENTS.md"]', '["AGENTS.md"]')]
    with closing(sqlite3.connect(data / "ingest.sqlite")) as db, db:
        db.execute(
            """UPDATE thread_provenance SET expected_instructions_json='["optional-guide.md","rules.md"]'
               WHERE source_id='gravity'"""
        )
    _run(tmp_path, data, "--source", "gravity")
    assert _rows(
        data,
        """SELECT expected_instructions_json,delivered_instructions_json
           FROM thread_provenance WHERE source_id='gravity'""",
    ) == [('["rules.md"]', '["optional-guide.md"]')]
    [snapshot] = list((data / "archives/antigravity").rglob("*.json"))
    assert CANARY not in snapshot.read_text()
    assert CANARY.encode() not in (data / "ingest.sqlite").read_bytes()
    anti.unlink()
    (data / "ingest.sqlite").unlink()
    _run(tmp_path, data, "--backfill")
    assert _rows(data, query) == totals
    assert _rows(
        data,
        """SELECT DISTINCT t.native_session_id,s.context_total_tokens,s.input_includes_cache
           FROM spans s JOIN threads t USING(thread_id)
           WHERE s.source_id='gravity' AND s.kind='llm' ORDER BY s.context_total_tokens""",
    ) == [("thread", 60, 0), ("thread", 62, 0)]
    for (wire,) in _rows(data, "SELECT summary_json FROM threads"):
        assert ThreadSummary.from_wire(json.loads(wire)).span_count >= 2
    _write(
        claude,
        first
        | {
            "timestamp": LATER,
            "requestId": "c",
            "message": message
            | {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "bad-edit",
                        "name": "Edit",
                        "input": {
                            "file_path": "/opt/shared/src/app.py",
                            "old_string": "a",
                            "new_string": "b\nc",
                        },
                    }
                ]
            },
        },
        {
            "timestamp": LATER,
            "type": "user",
            "sessionId": "c",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "bad-edit",
                        "is_error": True,
                        "content": "old_string not found",
                    }
                ]
            },
        },
        append=True,
    )
    _run(tmp_path, data, "--source", "claude")
    assert _rows(
        data,
        "SELECT COUNT(*), COUNT(error_hash) FROM spans WHERE source_id='claude' AND tool_name='Edit'",
    ) == [(1, 1)]
    assert _rows(
        data,
        "SELECT COUNT(*) FROM span_file_ops f JOIN spans s USING(span_id) "
        "WHERE s.source_id='claude' AND f.op IN ('edit','write')",
    ) == [(0,)]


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
    (repo / "app.py").write_text("value = 1\n")
    (repo / "test_app.py").write_text("assert 1\n")
    git("add", "rules.md", "app.py", "test_app.py")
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
    config = tmp_path / "config.toml"
    collision_dir = tmp_path / "collision"
    collision_dir.mkdir()
    sidecar = collision_dir / "ingest.sqlite-journal"
    sidecar.write_bytes(b"fixture")
    with config.open("a") as stream:
        stream.write(
            '[sources.disabled]\nadapter="guard_log"\nenabled=false\npath="collision/ingest.sqlite-journal"\n'
        )
    _run(tmp_path, collision_dir, "--source", "guard", ok=False)
    assert sidecar.read_bytes() == b"fixture"
    assert not (collision_dir / "ingest.sqlite").exists()
    _run(tmp_path, data, "--since", LATER, "--source", "guard")
    assert _rows(data, "SELECT mode FROM guard_events") == [("ACT",)]
    assert _rows(data, "SELECT * FROM watermarks") == []
    _run(tmp_path, data)
    with closing(sqlite3.connect(data / "ingest.sqlite")) as db, db:
        db.execute("UPDATE git_commits SET files_changed=NULL, repo_root_hash=NULL")
        db.execute("DELETE FROM git_commit_files")
    _run(tmp_path, data, "--backfill")
    assert _rows(
        data, "SELECT mode, scope FROM guard_events ORDER BY occurred_at_ms"
    ) == [("DRY", "thread"), ("ACT", "global")]
    assert _rows(data, "SELECT commit_sha, is_mainline FROM git_commits") == [(sha, 1)]
    assert _rows(
        data,
        """
        SELECT files_changed, insertions, deletions, prod_insertions, test_insertions, repo_root_hash
        FROM git_commits
    """,
    ) == [(3, 3, 0, 1, 1, hashlib.sha256(str(repo).encode()).hexdigest())]
    assert _rows(
        data,
        "SELECT rel_path, file_class, insertions, deletions FROM git_commit_files ORDER BY rel_path",
    ) == [
        ("app.py", "prod", 1, 0),
        ("rules.md", "docs", 1, 0),
        ("test_app.py", "test", 1, 0),
    ]
    [(wire,)] = _rows(data, "SELECT manifest_json FROM artifact_manifests")
    manifest = SkillArtifactManifest.from_wire(json.loads(wire))
    assert manifest.artifacts[0].git_sha == sha
    assert (
        manifest.artifacts[0].sha256
        == hashlib.sha256(artifact.read_bytes()).hexdigest()
    )
    assert manifest.artifacts[0].path == "repo/rules.md"
    for content in ("changed", CANARY):
        artifact.write_text(content)
        _run(tmp_path, data, "--source", "artifacts", "--backfill")
    query = "SELECT manifest_json FROM artifact_manifests ORDER BY captured_at_ms"
    history = [
        json.loads(wire)["artifacts"][0]["sha256"] for (wire,) in _rows(data, query)
    ]
    original_sha = manifest.artifacts[0].sha256
    changed_sha = hashlib.sha256(b"changed").hexdigest()
    assert history == [original_sha, changed_sha, original_sha]
    assert CANARY.encode() not in (data / "ingest.sqlite").read_bytes()
    assert (
        not (tmp_path / "env-data").exists()
        and not (tmp_path / "overlay-data").exists()
    )
    git("switch", "-c", "feature")
    (repo / "app.py").write_text("value = 1\nother = 2\n")
    identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
    git(*identity, "commit", "-am", "Add value")
    feature = git("rev-parse", "HEAD")
    git("switch", "main")
    git(*identity, "merge", "--no-ff", "feature", "-m", "Merge branch 'feature'")
    (repo / ".git/logs/refs/heads/feature").unlink(missing_ok=True)
    side = tmp_path / "side"
    git("worktree", "add", "--detach", str(side), feature)
    with closing(sqlite3.connect(data / "ingest.sqlite")) as db, db:
        db.execute(
            "INSERT INTO git_commit_files VALUES ('repo', ?, 'app.py', 'prod', 1, 0)",
            (git("rev-parse", "HEAD"),),
        )
    _run(tmp_path, data, "--source", "repo", "--backfill")
    assert _rows(
        data,
        """
        SELECT COUNT(*), COUNT(insertions), SUM(insertions) FROM git_commits
    """,
    ) == [(3, 2, 4)]
    assert _rows(data, "SELECT COUNT(*) FROM git_commit_files") == [(4,)]
    assert _rows(
        data,
        """SELECT base_sha,head_sha,status,commit_count,net_loc
           FROM git_branch_lanes WHERE branch='feature'""",
    ) == [(sha, feature, "merged", 1, 1)]
    assert _rows(
        data, "SELECT count(*) FROM git_branch_lanes WHERE status='merged'"
    ) == [(1,)]
    path_hash = hashlib.sha256(str(side).encode()).hexdigest()
    git("worktree", "remove", str(side))
    _run(tmp_path, data, "--source", "repo")
    assert _rows(
        data,
        "SELECT status,worktree_path_hash FROM git_branch_lanes WHERE branch IS NULL",
    ) == [("worktree_removed", path_hash)]
