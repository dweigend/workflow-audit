"""Read-only Stage 1.5 cohorts and shared event facts from the ingest store."""

import json
import sqlite3
import tomllib
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

type Row = dict[str, object]

WRITES = "('create', 'write', 'edit', 'delete')"
FETCH_TOOLS = """('read', 'read_file', 'read_text_file', 'get_file_contents', 'file_search', 'web_search',
                 'web_fetch', 'webfetch', 'fetch', 'search', 'grep', 'glob')"""
DONE_KINDS = "('done', 'assistant_done', 'completion_claim')"
CHECK_KINDS = "('verification', 'verify_gate', 'full_verification')"
LEGACY_ERRORS = tuple(
    sha256(json.dumps(value).encode()).hexdigest()
    for value in ("tool_error", "error", "failed")
)
CHECK_TOOLS = "('pytest', 'ruff', 'ty', 'verify', 'test', 'typecheck', 'lint')"
LLM_MODEL = "coalesce(nullif(s.executed_model, ''), nullif(s.requested_model, ''))"


@dataclass(frozen=True)
class Scope:
    start_ms: int
    end_ms: int
    source: str = "auto"
    project: str | None = None
    harness: str | None = None
    model: str | None = None
    limit: int = 10

    def params(self) -> Row:
        return {
            "start": self.start_ms,
            "end": self.end_ms,
            "source": self.source,
            "project": self.project,
            "harness": self.harness,
            "model": self.model,
            "limit": self.limit,
        }


def rows(db: sqlite3.Connection, query: str, scope: Scope) -> list[Row]:
    return [dict(row) for row in db.execute(query, scope.params())]


def ratio(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def collection(raw: str | None) -> set[str] | None:
    """Accept the string and identifier-record forms of ingest provenance."""
    if raw is None:
        return None
    result = set()
    for entry in json.loads(raw):
        if isinstance(entry, dict):
            entry = next(
                (
                    entry[key]
                    for key in ("name", "basename", "path", "skill", "skillName", "id")
                    if isinstance(entry.get(key), str) and entry[key]
                ),
                None,
            )
        if isinstance(entry, str) and (name := entry.replace("\\", "/").split("/")[-1]):
            result.add(name)
    return result


def _t3_sources(db: sqlite3.Connection, overlay: Path) -> None:
    path = overlay / "config.toml"
    config = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    names = {
        source
        for source, entry in config.get("sources", {}).items()
        if entry.get("adapter") == "t3_sqlite"
    }
    # Stores shared without the overlay still carry adapter-specific trace locators.
    names.update(
        row[0]
        for row in db.execute(
            """SELECT DISTINCT t.source_id FROM threads t
               WHERE t.source_id IN ('t3', 't3_sqlite') OR (
                 SELECT json_extract(s.span_json, '$.evidence[0].locator')
                 FROM spans s WHERE s.thread_id=t.thread_id
                 ORDER BY s.started_at_ms LIMIT 1
               ) GLOB 't3:*'"""
        )
    )
    db.execute("CREATE TEMP TABLE t3_sources (source_id TEXT PRIMARY KEY)")
    db.executemany("INSERT INTO t3_sources VALUES (?)", ((name,) for name in names))


def _inventory(db: sqlite3.Connection, scope: Scope) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
    metadata = ", ".join(
        f"t.{name}" if name in columns else f"NULL AS {name}"
        for name in ("branch", "project_name")
    )
    db.execute(
        f"""CREATE TEMP TABLE inventory AS
           SELECT t.thread_id, t.source_id, t.harness, t.native_session_id,
                  t.project_key, t.workspace_root_hash, t.parent_thread_id,
                  {metadata},
                  t.title, t.worktree_strategy, t.worktree_trigger, t.worktree_flag,
                  t.started_at_ms, t.updated_at_ms,
                  t.source_id IN (SELECT source_id FROM t3_sources) AS is_t3,
                  EXISTS(SELECT 1 FROM spans s WHERE s.thread_id=t.thread_id
                        AND s.started_at_ms BETWEEN :start AND :end) AS active
           FROM threads t WHERE t.started_at_ms <= :end""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX inventory_id ON inventory(thread_id)")
    db.execute(
        "CREATE INDEX inventory_session ON inventory(harness, native_session_id, is_t3)"
    )
    # Resolve T3 references to their active native trace in auto mode.
    db.execute(
        """CREATE TEMP TABLE thread_aliases AS
           SELECT i.thread_id, (
               SELECT n.thread_id FROM inventory n WHERE n.harness=i.harness
                 AND n.native_session_id=i.native_session_id AND NOT n.is_t3 AND n.active
               ORDER BY n.updated_at_ms DESC, n.thread_id LIMIT 1
           ) AS native_id
           FROM inventory i WHERE :source='auto' AND i.is_t3 AND i.native_session_id IS NOT NULL""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX aliases_id ON thread_aliases(thread_id)")
    db.execute(
        """CREATE TEMP TABLE represented AS
           SELECT i.*,
                  (SELECT p.thread_id FROM inventory p
                   WHERE p.harness=i.harness AND p.native_session_id=i.native_session_id
                     AND p.is_t3<>i.is_t3
                   ORDER BY p.active DESC, p.updated_at_ms DESC, p.thread_id LIMIT 1) AS sibling_id
           FROM inventory i LEFT JOIN thread_aliases a ON a.thread_id=i.thread_id
           WHERE i.active AND (
             :source='all' OR :source='t3' AND i.is_t3 OR :source='native' AND NOT i.is_t3
             OR :source='auto' AND a.native_id IS NULL
           )""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX represented_id ON represented(thread_id)")


def prepare(db: sqlite3.Connection, scope: Scope, overlay: Path) -> None:
    """Materialize small, indexed cohorts on a consistent read-only snapshot."""
    db.row_factory = sqlite3.Row
    version = db.execute(
        "SELECT value FROM schema_meta WHERE key='schema_version'"
    ).fetchone()
    if version is None or version[0] != "1":
        raise ValueError("Unsupported ingest.sqlite schema version")
    columns = {row[1] for row in db.execute("PRAGMA table_info(spans)")}
    if "result_tokens_est" not in columns:
        raise ValueError("Stage 1.5 telemetry is missing. Run workflow-ingest first.")
    db.execute("PRAGMA temp_store=MEMORY")
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='review_outcomes'"
    ).fetchone():
        db.execute(
            """CREATE TEMP VIEW review_outcomes AS SELECT
               NULL AS thread_id,NULL AS parent_thread_id,NULL AS reviewer_model,
               NULL AS implementer_model,NULL AS round_index,NULL AS verdict,
               NULL AS score_10,NULL AS blocker_count,NULL AS started_at_ms,
               NULL AS completed_at_ms WHERE 0"""
        )
    _t3_sources(db, overlay)
    _inventory(db, scope)
    db.execute(
        """CREATE TEMP TABLE delegation_links AS
           SELECT d.*,
                  row_number() OVER (PARTITION BY child_thread_id
                    ORDER BY started_at_ms DESC, delegation_id DESC) AS position
           FROM delegations d WHERE started_at_ms IS NULL OR started_at_ms <= :end""",
        scope.params(),
    )
    db.execute(
        "CREATE INDEX links_child ON delegation_links(child_thread_id, position)"
    )
    db.execute("CREATE INDEX links_parent ON delegation_links(parent_thread_id)")
    db.execute(
        f"""CREATE TEMP TABLE session_facts AS
           SELECT r.thread_id, r.sibling_id, r.harness, r.is_t3, r.started_at_ms, r.native_session_id,
                  CASE WHEN r.is_t3 THEN r.thread_id WHEN :source='auto' THEN sibling.thread_id
                    END AS t3_thread_id,
                  coalesce(metadata.title, r.title, sibling.title) AS title,
                  coalesce(metadata.project_key, r.project_key, sibling.project_key) AS project_key,
                  coalesce(metadata.project_name, r.project_name, sibling.project_name) AS project_name,
                  coalesce(metadata.branch, r.branch, sibling.branch) AS branch,
                  coalesce(metadata.workspace_root_hash, r.workspace_root_hash,
                           sibling.workspace_root_hash) AS root_hash,
                  coalesce(metadata.worktree_strategy, r.worktree_strategy,
                           sibling.worktree_strategy) AS strategy,
                  coalesce(metadata.worktree_trigger, r.worktree_trigger,
                           sibling.worktree_trigger) AS trigger,
                  max(r.worktree_flag, coalesce(sibling.worktree_flag, 0)) AS worktree,
                  coalesce(d.parent_thread_id, metadata.parent_thread_id, r.parent_thread_id,
                           sibling.parent_thread_id) AS recorded_parent_id,
                  coalesce(d.origin, 'unknown') AS caller,
                  nullif(trim(d.role), '') AS declared_role,
                  CASE WHEN r.is_t3 THEN 'T3 aggregate turn'
                       WHEN r.harness IN ('claude_code','codex') THEN 'Native API call'
                       ELSE 'Native LLM span' END AS llm_turn_unit,
                  (SELECT {LLM_MODEL} FROM spans s
                   WHERE s.thread_id=r.thread_id AND s.kind='llm'
                     AND s.started_at_ms BETWEEN :start AND :end
                     AND {LLM_MODEL} IS NOT NULL
                   ORDER BY s.started_at_ms DESC, s.span_id DESC LIMIT 1) AS model
           FROM represented r LEFT JOIN inventory sibling ON sibling.thread_id=r.sibling_id
           LEFT JOIN inventory metadata ON metadata.thread_id=sibling.thread_id
                AND :source='auto' AND NOT r.is_t3
           LEFT JOIN delegation_links d ON d.child_thread_id=
                CASE WHEN r.is_t3 THEN r.thread_id ELSE coalesce(r.sibling_id, r.thread_id) END
                AND d.position=1""",
        scope.params(),
    )
    db.execute(
        """CREATE TEMP TABLE sessions AS
           SELECT s.*, o.thread_id IS NOT NULL AS has_review_outcome,
             coalesce(a.native_id,s.recorded_parent_id,o.parent_thread_id) AS parent_id, CASE
             WHEN o.thread_id IS NOT NULL THEN 'review'
             WHEN lower(declared_role) IN ('compact','compaction','compactor') THEN 'compaction'
             WHEN lower(declared_role) IN ('review','reviewer','council','review_interview',
                                          'code_review') THEN 'review'
             WHEN lower(declared_role) IN ('implement','implementation','implementer','worker')
                  THEN 'implementation'
             WHEN lower(declared_role) IN ('research','researcher','explorer') THEN 'research'
             WHEN declared_role IS NULL AND t3_thread_id IS NOT NULL
                  AND recorded_parent_id IS NOT NULL THEN CASE
                  WHEN lower(title) GLOB '[[]review[]]*' OR (lower(title) GLOB 'review:*' OR lower(title) GLOB 'review *')
                       THEN 'review'
                  WHEN lower(title) GLOB '[[]implementation[]]*' OR (lower(title) GLOB 'implementation:*' OR lower(title) GLOB 'implement *')
                       THEN 'implementation'
                  WHEN lower(title) GLOB '[[]research[]]*' OR lower(title) GLOB 'research:*'
                       THEN 'research'
                  WHEN lower(title) GLOB '[[]compaction[]]*' OR lower(title) GLOB 'compaction:*'
                       THEN 'compaction'
                  ELSE 'helper_other'
             END
             WHEN recorded_parent_id IS NULL AND declared_role IS NULL
                  AND coalesce(t3_thread_id,s.thread_id) NOT GLOB 'thread:delegated-task:*'
                  THEN 'main_root'
             ELSE 'helper_other'
           END AS role
           FROM session_facts s LEFT JOIN review_outcomes o ON o.thread_id=s.t3_thread_id
           LEFT JOIN thread_aliases a ON a.thread_id=coalesce(s.recorded_parent_id,o.parent_thread_id)"""
    )
    db.execute("CREATE UNIQUE INDEX sessions_id ON sessions(thread_id)")
    db.execute(
        """CREATE TEMP TABLE cohort AS
           SELECT * FROM sessions s WHERE (:project IS NULL OR s.project_key=:project OR s.project_name=:project)
             AND (:harness IS NULL OR s.harness=:harness)
             AND (:model IS NULL OR s.model=:model)""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX cohort_id ON cohort(thread_id)")


def prepare_files(
    db: sqlite3.Connection, scope: Scope, *, all_writers: bool = False
) -> None:
    # Start with the selected threads so a single trace never scans all file ops.
    db.execute(
        """CREATE TEMP TABLE file_events AS
           SELECT f.thread_id, f.span_id, f.rel_path, f.op, f.file_class, f.lines_added,
                  f.lines_deleted, s.started_at_ms AS at, s.duration_ms
           FROM """
        + ("sessions" if all_writers else "cohort")
        + """ c CROSS JOIN span_file_ops f ON c.thread_id=f.thread_id
           JOIN spans s ON s.span_id=f.span_id WHERE s.kind<>'checkpoint' AND s.started_at_ms BETWEEN :start AND :end""",
        scope.params(),
    )
    db.execute("CREATE INDEX file_events_span ON file_events(span_id, op)")
    db.execute("CREATE INDEX file_events_thread ON file_events(thread_id, rel_path)")


def prepare_turns(db: sqlite3.Connection, scope: Scope) -> None:
    db.execute(
        """CREATE TEMP TABLE turn_usage AS
           SELECT c.thread_id, count(*) FILTER (WHERE s.kind='llm') AS turns,
                  count(*) FILTER (WHERE s.kind='compaction') AS compactions,
                  sum(s.cache_write_tokens) FILTER (WHERE s.kind='llm') AS cache_writes,
                  sum(s.duration_ms) FILTER (WHERE s.kind='llm') AS llm_duration
           FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
             AND s.started_at_ms BETWEEN :start AND :end
           WHERE s.kind IN ('llm','compaction') GROUP BY c.thread_id""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX turn_usage_thread ON turn_usage(thread_id)")


def prepare_signals(db: sqlite3.Connection, scope: Scope) -> None:
    """Materialize proven repeats and verification findings, with both event endpoints."""
    db.execute(
        f"""CREATE TEMP TABLE signals AS
        WITH candidates AS (
          SELECT s.thread_id, s.span_id,
                 s.started_at_ms+coalesce(s.duration_ms,0) AS at,
                 s.tool_name, s.tool_args_hash, nullif(s.error_hash, '') AS error_hash,
                 nullif(s.result_hash, '') AS result_hash, s.exit_code,
                 s.kind IN {DONE_KINDS} AS done,
                 s.kind IN {CHECK_KINDS} OR lower(s.tool_name) IN {CHECK_TOOLS} AS checked,
                 CASE WHEN s.kind IN {CHECK_KINDS} THEN
                   coalesce(json_extract(s.span_json, '$.status'),
                     json_extract(CASE WHEN json_valid(json_extract(s.span_json,
                       '$.evidence[0].detail')) THEN json_extract(s.span_json,
                       '$.evidence[0].detail') END, '$.status'))
                 END AS status,
                 EXISTS (SELECT 1 FROM file_events f WHERE f.span_id=s.span_id AND f.op IN {WRITES})
                   AS edited,
                 s.kind IN ('tool','tool_substep') AND (lower(s.tool_name) IN {FETCH_TOOLS} OR EXISTS (
                   SELECT 1 FROM file_events f WHERE f.span_id=s.span_id AND f.op='read')
                 ) AS fetched,
                 coalesce(s.duration_ms, 0) AS duration_ms
          FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
            AND s.started_at_ms BETWEEN :start AND :end
          WHERE s.kind IN {DONE_KINDS} OR s.kind IN {CHECK_KINDS}
             OR (s.kind IN ('tool','tool_substep') AND
                 (s.tool_args_hash IS NOT NULL OR lower(s.tool_name) IN {CHECK_TOOLS}))
             OR EXISTS (SELECT 1 FROM file_events f WHERE f.span_id=s.span_id AND f.op IN {WRITES})
        ), timeline AS (
          SELECT *, sum(edited) OVER trail AS edit_epoch
          FROM candidates WINDOW trail AS (
            PARTITION BY thread_id ORDER BY at, span_id ROWS UNBOUNDED PRECEDING)
        ), repeats AS (
          SELECT thread_id, span_id, at, duration_ms, 'identical_error_retry' AS mode,
                 lag(span_id) OVER (PARTITION BY thread_id, tool_name, tool_args_hash, error_hash
                   ORDER BY at, span_id) AS prior_span_id
          FROM timeline WHERE tool_name<>'' AND tool_args_hash<>''
            AND error_hash NOT IN (:legacy_tool_error,:legacy_error,:legacy_failed)
          UNION ALL
          SELECT thread_id, span_id, at, duration_ms, 'duplicate_fetch',
                 lag(span_id) OVER (PARTITION BY thread_id, tool_name, tool_args_hash, result_hash, edit_epoch
                   ORDER BY at, span_id)
          FROM timeline WHERE fetched AND NOT edited AND error_hash IS NULL
            AND coalesce(exit_code, 0)=0 AND tool_name<>'' AND tool_args_hash<>'' AND result_hash IS NOT NULL
        ), verification AS (
          SELECT *, max(CASE WHEN checked THEN position END) OVER trail AS check_pos,
                    max(CASE WHEN edited THEN position END) OVER trail AS edit_pos
          FROM (
            SELECT *, row_number() OVER (PARTITION BY thread_id ORDER BY at, span_id) AS position
            FROM timeline WHERE done OR checked OR edited
          )
          WINDOW trail AS (PARTITION BY thread_id ORDER BY position ROWS UNBOUNDED PRECEDING)
        ), claims AS (
          SELECT d.thread_id, d.span_id, d.at, 0 AS duration_ms,
                 CASE
                   WHEN v.error_hash IS NOT NULL OR v.exit_code<>0
                        OR v.status IN ('failed','error','red') THEN 'contradicted_done'
                   WHEN (d.edit_pos IS NOT NULL AND (v.position IS NULL OR v.position<d.edit_pos))
                        OR (v.position IS NOT NULL AND v.exit_code IS NULL AND
                            coalesce(v.status, '') NOT IN ('passed','success','green'))
                   THEN 'unverified_done'
                 END AS mode,
                 coalesce(v.span_id, e.span_id) AS prior_span_id,
                 e.span_id AS file_span_id
          FROM verification d
          LEFT JOIN verification v ON v.thread_id=d.thread_id AND v.position=d.check_pos
          LEFT JOIN verification e ON e.thread_id=d.thread_id AND e.position=d.edit_pos
          WHERE d.done
        )
        SELECT *, span_id AS file_span_id FROM repeats WHERE prior_span_id IS NOT NULL
        UNION ALL SELECT * FROM claims WHERE mode IS NOT NULL""",
        dict(zip(("legacy_tool_error", "legacy_error", "legacy_failed"), LEGACY_ERRORS))
        | scope.params(),
    )
    db.execute("CREATE INDEX signals_thread ON signals(thread_id, at)")


def verification_coverage(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    return rows(
        db,
        f"""SELECT count(*) FILTER (WHERE s.kind IN {DONE_KINDS}) AS completionClaims,
                  count(*) FILTER (WHERE s.kind IN {CHECK_KINDS} OR lower(s.tool_name) IN {CHECK_TOOLS})
                    AS recordedChecks
           FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
             AND s.started_at_ms BETWEEN :start AND :end
           WHERE s.kind<>'checkpoint'""",
        scope,
    )
