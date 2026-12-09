"""Read-only Stage 1.5 cohorts and shared event facts from the ingest store."""

import json
import re
import sqlite3
import tomllib
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from typing import TypedDict

type Row = dict[str, object]

WRITES = "('create', 'write', 'edit', 'delete')"
FETCH_NAMES = frozenset(
    [
        "read",
        "read_file",
        "read_text_file",
        "get_file_contents",
        "file_search",
        "web_search",
        "web_fetch",
        "webfetch",
        "fetch",
        "search",
        "grep",
        "glob",
    ]
)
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


PROVENANCE_FIELDS = {
    "expected": "expected_instructions_json",
    "delivered": "delivered_instructions_json",
    "available": "skills_available_json",
    "loaded": "skills_loaded_json",
}
PROVENANCE_NAMES = ("name", "basename", "path", "skill", "skillName", "id")


def prepare_provenance(db: sqlite3.Connection) -> None:
    col = optional(db, "thread_provenance")
    fields = ", ".join(
        f"{col(column)} AS {name}" for name, column in PROVENANCE_FIELDS.items()
    )
    source = (
        "FROM thread_provenance" if has_table(db, "thread_provenance") else "WHERE 0"
    )
    db.execute(
        f"CREATE TEMP VIEW provenance AS SELECT {col('thread_id')} AS thread_id,{fields} {source}"
    )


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
                    for key in PROVENANCE_NAMES
                    if isinstance(entry.get(key), str) and entry[key]
                ),
                None,
            )
        if isinstance(entry, str) and (name := entry.replace("\\", "/").split("/")[-1]):
            result.add(name)
    return result


def _t3_sources(db: sqlite3.Connection, overlay: Path, dashboard: bool = False) -> None:
    path = overlay / "config.toml"
    try:
        config = (
            tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        )
    except (OSError, ValueError):
        if not dashboard:
            raise
        config = {}
    names = {
        source
        for source, entry in config.get("sources", {}).items()
        if entry.get("adapter") == "t3_sqlite"
    }
    # Stores shared without the overlay still carry adapter-specific trace locators.
    names.update(("t3", "t3_sqlite"))
    if not dashboard:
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


def optional(db: sqlite3.Connection, table: str, prefix: str = ""):
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    return lambda name: f"{prefix}{name}" if name in columns else "NULL"


def _latest_model(thread: str, *, windowed: bool = True) -> str:
    window = "AND s.started_at_ms BETWEEN :start AND :end" if windowed else ""
    return f"""(SELECT {LLM_MODEL} FROM spans s
        WHERE s.thread_id={thread} AND s.kind='llm' AND {LLM_MODEL} IS NOT NULL {window}
        ORDER BY s.started_at_ms DESC,s.span_id DESC LIMIT 1)"""


def _load_sessions(
    db: sqlite3.Connection,
    scope: Scope,
    overlay: Path,
    *,
    dashboard: bool = False,
    focus: str | None = None,
) -> None:
    db.row_factory = sqlite3.Row
    version = db.execute(
        "SELECT value FROM schema_meta WHERE key='schema_version'"
    ).fetchone()
    if version is None or version[0] != "1":
        raise ValueError("Unsupported ingest.sqlite schema version")
    if not dashboard and optional(db, "spans")("result_tokens_est") == "NULL":
        raise ValueError("Stage 1.5 telemetry is missing. Run workflow-ingest first.")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA mmap_size=2147483648")
    if dashboard:
        db.create_function("base_model", 1, base_model, deterministic=True)
    if not has_table(db, "review_outcomes"):
        _empty_view(
            db,
            "review_outcomes",
            "thread_id parent_thread_id reviewer_model "
            "implementer_model round_index verdict score_10 blocker_count started_at_ms completed_at_ms",
        )
    _t3_sources(db, overlay, dashboard)
    col = optional(db, "threads", "t.")
    native = f"""coalesce({col("native_session_id")},CASE WHEN t.harness='antigravity'
        AND t.thread_id GLOB 'antigravity:*' THEN substr(t.thread_id,13) END)"""
    optional_metadata = [
        col(name) + f" AS {name}"
        for name in (
            "branch",
            "project_name",
            "workspace_root_hash",
            "worktree_strategy",
            "worktree_trigger",
        )
    ]
    metadata = ", ".join(
        [
            *optional_metadata,
            f"{native if dashboard else col('native_session_id')} AS native_session_id",
        ]
    )
    focused = (
        ""
        if focus is None
        else f"""AND (t.thread_id=:focus OR {native}=:focus OR {native}=(
        SELECT nullif({native},'') FROM threads t WHERE t.thread_id=:focus))"""
    )
    delegated = "OR t.thread_id GLOB 'thread:delegated-task:*'" if dashboard else ""
    db.execute(
        f"""CREATE TEMP TABLE inventory AS
        SELECT t.thread_id,t.source_id,t.harness,t.project_key,t.parent_thread_id,{metadata},
               t.title,t.worktree_flag,t.started_at_ms,t.ended_at_ms,t.updated_at_ms,
               (t.source_id IN (SELECT source_id FROM t3_sources) {delegated}) AS is_t3,
               EXISTS(SELECT 1 FROM spans s WHERE s.thread_id=t.thread_id
                      AND s.started_at_ms BETWEEN :start AND :end) AS active
        FROM threads t WHERE t.started_at_ms<=:end {focused}""",
        scope.params() | {"focus": focus},
    )
    db.execute("CREATE UNIQUE INDEX inventory_id ON inventory(thread_id)")
    # A focused dashboard only uses delegation metadata for members of its session.
    linked = (
        ""
        if focus is None
        else """AND (
        d.child_thread_id IN (SELECT thread_id FROM inventory)
        OR d.parent_thread_id IN (SELECT thread_id FROM inventory))"""
    )
    db.execute(
        f"""CREATE TEMP TABLE delegation_links AS
        SELECT d.*,row_number() OVER (PARTITION BY child_thread_id
            ORDER BY started_at_ms DESC,delegation_id DESC) AS position
        FROM delegations d WHERE (started_at_ms IS NULL OR started_at_ms<=:end) {linked}""",
        scope.params(),
    )
    if not dashboard:
        db.execute(
            "CREATE INDEX links_child ON delegation_links(child_thread_id,position)"
        )


def prepare(db: sqlite3.Connection, scope: Scope, overlay: Path) -> None:
    """Materialize indexed CLI cohorts on a consistent read-only snapshot."""
    _load_sessions(db, scope, overlay)
    db.execute(
        "CREATE INDEX inventory_session ON inventory(harness,native_session_id,is_t3)"
    )
    db.execute(
        """CREATE TEMP TABLE thread_aliases AS
        SELECT i.thread_id,(SELECT n.thread_id FROM inventory n WHERE n.harness=i.harness
            AND n.native_session_id=i.native_session_id AND NOT n.is_t3 AND n.active
            ORDER BY n.updated_at_ms DESC,n.thread_id LIMIT 1) AS native_id
        FROM inventory i WHERE :source='auto' AND i.is_t3 AND i.native_session_id IS NOT NULL""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX aliases_id ON thread_aliases(thread_id)")
    prefer_sibling = ":source='auto' AND NOT r.is_t3"
    metadata = ", ".join(
        f"coalesce(IIF({prefer_sibling},p.{column},NULL),r.{column},p.{column}) AS {alias}"
        for column, alias in (
            ("title", "title"),
            ("project_key", "project_key"),
            ("project_name", "project_name"),
            ("branch", "branch"),
            ("workspace_root_hash", "root_hash"),
            ("worktree_strategy", "strategy"),
            ("worktree_trigger", "trigger"),
        )
    )
    db.create_function("session_role", 6, _session_role, deterministic=True)
    db.execute(
        f"""CREATE TEMP TABLE sessions AS
        WITH represented AS MATERIALIZED (
            SELECT i.*,(SELECT p.thread_id FROM inventory p WHERE p.harness=i.harness
                AND p.native_session_id=i.native_session_id AND p.is_t3<>i.is_t3
                ORDER BY p.active DESC,p.updated_at_ms DESC,p.thread_id LIMIT 1) AS sibling_id
            FROM inventory i LEFT JOIN thread_aliases a USING(thread_id)
            WHERE i.active AND (:source='all' OR :source='t3' AND i.is_t3
                OR :source='native' AND NOT i.is_t3 OR :source='auto' AND a.native_id IS NULL)
        ), facts AS MATERIALIZED (
            SELECT r.thread_id,r.sibling_id,r.harness,r.is_t3,r.started_at_ms,r.native_session_id,
                   CASE WHEN r.is_t3 THEN r.thread_id WHEN :source='auto' THEN p.thread_id END AS t3_thread_id,
                   {metadata},max(r.worktree_flag,coalesce(p.worktree_flag,0)) AS worktree,
                   coalesce(d.parent_thread_id,IIF({prefer_sibling},p.parent_thread_id,NULL),
                            r.parent_thread_id,p.parent_thread_id) AS recorded_parent_id,
                   coalesce(d.origin,'unknown') AS caller,nullif(trim(d.role),'') AS declared_role,
                   CASE WHEN r.is_t3 THEN 'T3 aggregate turn' WHEN r.harness IN ('claude_code','codex')
                        THEN 'Native API call' ELSE 'Native LLM span' END AS llm_turn_unit,
                   {_latest_model("r.thread_id")} AS model
            FROM represented r LEFT JOIN inventory p ON p.thread_id=r.sibling_id
            LEFT JOIN delegation_links d ON d.child_thread_id=
                IIF(r.is_t3,r.thread_id,coalesce(r.sibling_id,r.thread_id)) AND d.position=1
        )
        SELECT s.*,o.thread_id IS NOT NULL AS has_review_outcome,
               coalesce(a.native_id,s.recorded_parent_id,o.parent_thread_id) AS parent_id,
               session_role(lower(declared_role),lower(title),recorded_parent_id,
                   t3_thread_id IS NOT NULL,coalesce(t3_thread_id,s.thread_id),
                   o.thread_id IS NOT NULL) AS role
        FROM facts s LEFT JOIN review_outcomes o ON o.thread_id=s.t3_thread_id
        LEFT JOIN thread_aliases a ON a.thread_id=coalesce(s.recorded_parent_id,o.parent_thread_id)""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX sessions_id ON sessions(thread_id)")
    db.execute(
        """CREATE TEMP TABLE cohort AS SELECT * FROM sessions
        WHERE (:project IS NULL OR :project IN (project_key,project_name))
          AND (:harness IS NULL OR harness=:harness) AND (:model IS NULL OR model=:model)""",
        scope.params(),
    )
    db.execute("CREATE UNIQUE INDEX cohort_id ON cohort(thread_id)")


def _empty_view(db: sqlite3.Connection, name: str, columns: str) -> None:
    fields = ", ".join(f"NULL AS {col}" for col in columns.split())
    db.execute(f"CREATE TEMP VIEW {name} AS SELECT {fields} WHERE 0")


def has_table(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (name,)).fetchone()
        is not None
    )


def prepare_files(
    db: sqlite3.Connection,
    scope: Scope,
    *,
    all_writers: bool = False,
    dashboard: bool = False,
) -> None:
    if not has_table(db, "span_file_ops"):
        _empty_view(
            db,
            "span_file_ops",
            "thread_id span_id rel_path op file_class lines_added lines_deleted",
        )
    # Start with the selected threads so a single trace never scans all file ops.
    threads = "sessions" if all_writers else "cohort"
    db.execute(
        f"""CREATE TEMP TABLE file_events AS
        SELECT f.thread_id,f.span_id,f.rel_path,f.op,f.file_class,f.lines_added,
               f.lines_deleted,s.started_at_ms AS at,s.duration_ms
        FROM {threads} c CROSS JOIN span_file_ops f ON c.thread_id=f.thread_id
        JOIN spans s ON s.span_id=f.span_id
        WHERE s.kind<>'checkpoint' AND s.started_at_ms BETWEEN :start AND :end""",
        scope.params(),
    )
    if dashboard:
        db.execute(
            f"CREATE INDEX file_edits_time ON file_events(thread_id,at) WHERE op IN {WRITES}"
        )
    else:
        db.execute("CREATE INDEX file_events_span ON file_events(span_id, op)")
        db.execute(
            "CREATE INDEX file_events_thread ON file_events(thread_id, rel_path)"
        )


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


type RepeatCall = tuple[
    int, str, str | None, str | None, str | None, str | None, int | None
]
type RepeatKey = tuple[str, str, str, str] | tuple[str, str, str, str, int]


@dataclass(slots=True)
class ToolHistory:
    reads: set[str] = field(default_factory=set)
    writes: list[tuple[int, str]] = field(default_factory=list)
    written: set[str] = field(default_factory=set)
    prior: dict[RepeatKey, str] = field(default_factory=dict)

    def record(
        self, call: RepeatCall, *, fetchable: bool = True
    ) -> tuple[str, str] | None:
        key = self._repeat_key(call, fetchable)
        if key is None:
            return None
        previous = self.prior.get(key)
        self.prior[key] = call[1]
        return (key[0], previous) if previous is not None else None

    def _repeat_key(self, call: RepeatCall, fetchable: bool) -> RepeatKey | None:
        ended, span, tool, args, error, result, exit_code = call
        if not tool or not args:
            return None
        if error and error not in LEGACY_ERRORS:
            return "identical_error_retry", tool, args, error
        if (
            fetchable
            and result
            and not error
            and not exit_code
            and span not in self.written
            and (tool.lower() in FETCH_NAMES or span in self.reads)
        ):
            return (
                "duplicate_fetch",
                tool,
                args,
                result,
                bisect_right(self.writes, (ended, span)),
            )
        return None


def repeat_fields(db: sqlite3.Connection) -> tuple[str, str]:
    span = optional(db, "spans", "s.")
    return (
        f"s.tool_name,s.tool_args_hash,s.error_hash,{span('result_hash')},{span('exit_code')}",
        f"s.tool_args_hash<>'' AND s.tool_name<>'' AND (s.error_hash<>'' OR {span('result_hash')}<>'')",
    )


def tool_history(db: sqlite3.Connection) -> dict[str, ToolHistory]:
    activity = {}
    events = db.execute(f"""SELECT thread_id,span_id,at+coalesce(duration_ms,0),
         max(op='read'),max(op IN {WRITES}) FROM file_events
         WHERE thread_id IN (SELECT thread_id FROM cohort)
         GROUP BY thread_id,span_id ORDER BY thread_id""")
    for tid, group in groupby(events, key=lambda row: row[0]):
        files = ToolHistory()
        for _, span, ended, read, write in group:
            if read:
                files.reads.add(span)
            if write:
                files.writes.append((ended, span))
                files.written.add(span)
        files.writes.sort()
        activity[tid] = files
    return activity


def _prepare_claims(db: sqlite3.Connection, scope: Scope, exit_code: str) -> None:
    db.execute(
        f"""INSERT INTO signals
        WITH candidates AS (
          SELECT s.thread_id,s.span_id,s.started_at_ms+coalesce(s.duration_ms,0) AS at,
                 nullif(s.error_hash,'') AS error_hash,{exit_code} AS exit_code,
                 s.kind IN {DONE_KINDS} AS done,
                 s.kind IN {CHECK_KINDS} OR lower(s.tool_name) IN {CHECK_TOOLS} AS checked,
                 EXISTS (SELECT 1 FROM file_events f WHERE f.span_id=s.span_id AND f.op IN {WRITES}) AS edited,
                 CASE WHEN s.kind IN {CHECK_KINDS} THEN
                   coalesce(json_extract(s.span_json,'$.status'),
                     json_extract(CASE WHEN json_valid(json_extract(s.span_json,'$.evidence[0].detail'))
                                       THEN json_extract(s.span_json,'$.evidence[0].detail') END,'$.status'))
                 END AS status
          FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
            AND s.started_at_ms BETWEEN :start AND :end
          WHERE s.kind IN {DONE_KINDS} OR s.kind IN {CHECK_KINDS}
             OR (s.kind IN ('tool','tool_substep') AND lower(s.tool_name) IN {CHECK_TOOLS})
             OR EXISTS (SELECT 1 FROM file_events f WHERE f.span_id=s.span_id AND f.op IN {WRITES})
        ), verification AS (
          SELECT *,max(position) FILTER (WHERE checked) OVER trail AS check_pos,
                   max(position) FILTER (WHERE edited) OVER trail AS edit_pos
          FROM (
            SELECT *, row_number() OVER (PARTITION BY thread_id ORDER BY at,span_id) AS position
            FROM candidates
          )
          WINDOW trail AS (PARTITION BY thread_id ORDER BY position ROWS UNBOUNDED PRECEDING)
        )
        SELECT d.thread_id,d.span_id,d.at,0,
               CASE WHEN v.error_hash IS NOT NULL OR v.exit_code<>0
                          OR v.status IN ('failed','error','red') THEN 'contradicted_done'
                    WHEN (d.edit_pos IS NOT NULL AND (v.position IS NULL OR v.position<d.edit_pos))
                         OR (v.position IS NOT NULL AND v.exit_code IS NULL AND
                             coalesce(v.status,'') NOT IN ('passed','success','green'))
                         THEN 'unverified_done' END AS mode,
               coalesce(v.span_id,e.span_id),e.span_id
        FROM verification d
        LEFT JOIN verification v ON v.thread_id=d.thread_id AND v.position=d.check_pos
        LEFT JOIN verification e ON e.thread_id=d.thread_id AND e.position=d.edit_pos
        WHERE d.done AND mode IS NOT NULL""",
        scope.params(),
    )


def prepare_signals(
    db: sqlite3.Connection, scope: Scope, *, verification: bool = True
) -> None:
    """Materialize repeat links and completion claims with both event endpoints."""
    span = optional(db, "spans", "s.")
    db.execute(
        "CREATE TEMP TABLE signals(thread_id,span_id,at,duration_ms,mode,prior_span_id,file_span_id)"
    )
    if verification:
        _prepare_claims(db, scope, span("exit_code"))
    files = tool_history(db)
    fields, repeats = repeat_fields(db)
    events = db.execute(
        f"""SELECT c.thread_id,s.started_at_ms+coalesce(s.duration_ms,0) AS at,
          s.span_id,{fields},coalesce(s.duration_ms,0),s.kind IN ('tool','tool_substep')
        FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
        WHERE s.started_at_ms BETWEEN :start AND :end AND (
          s.kind IN ('tool','tool_substep') AND ({repeats})
          OR :verification AND s.tool_name<>'' AND s.tool_args_hash<>'' AND s.error_hash<>''
             AND (s.kind IN {DONE_KINDS} OR s.kind IN {CHECK_KINDS} OR EXISTS (
                SELECT 1 FROM file_events f WHERE f.span_id=s.span_id AND f.op IN {WRITES})))
        ORDER BY c.thread_id,at,s.span_id""",
        scope.params() | {"verification": verification},
    )
    events.row_factory = None
    for tid, group in groupby(events, key=lambda row: row[0]):
        history, matches = files.get(tid) or ToolHistory(), []
        for event in group:
            _, at, sid, *_, duration, fetchable = event
            if match := history.record(event[1:8], fetchable=fetchable):
                mode, prior = match
                matches.append((tid, sid, at, duration, mode, prior, sid))
        db.executemany("INSERT INTO signals VALUES (?,?,?,?,?,?,?)", matches)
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


@lru_cache(maxsize=256)
def base_model(model: str | None) -> str | None:
    if not model:
        return model
    name = re.sub(r"^[a-z][\w-]*:(?=\S)", "", model, flags=re.IGNORECASE | re.ASCII)
    return re.sub(
        r"-(?:tiered-)?(?:minimal|low|medium|high|xhigh|max)$",
        "",
        name,
        flags=re.IGNORECASE,
    )


ROLE_NAMES: dict[str, str] = {
    alias: role
    for role, aliases in (
        ("review", "review reviewer council review_interview code_review"),
        ("implementation", "implement implementation implementer worker"),
        ("research", "research researcher explorer"),
        ("compaction", "compact compaction compactor"),
        ("orchestrator", "orchestrator"),
    )
    for alias in aliases.split()
}


TITLE_ROLE_PREFIXES = {
    "review": ("[review]", "review:", "review "),
    "implementation": ("[implementation]", "implementation:", "implement "),
    "research": ("[research]", "research:"),
    "compaction": ("[compaction]", "compaction:"),
}


def _session_role(
    role: str | None,
    title: str | None,
    parent: str | None,
    is_t3: bool,
    thread_id: str,
    reviewed: bool,
    *,
    dashboard: bool = False,
) -> str:
    if reviewed:
        return "review"
    if role:
        canonical = ROLE_NAMES.get(role, "helper_other")
        return (
            "helper_other"
            if canonical == "orchestrator" and not dashboard
            else canonical
        )
    root_parent = not parent if dashboard else parent is None
    if root_parent and not thread_id.startswith("thread:delegated-task:"):
        return "main_root"
    if not is_t3 or (not dashboard and parent is None):
        return "helper_other"
    if dashboard:
        hint = re.match(
            r"^\[?(review|implementation|implement|research|compaction)\b",
            title or "",
            re.IGNORECASE | re.ASCII,
        )
        return ROLE_NAMES[hint[1].lower()] if hint else "helper_other"
    return next(
        (
            name
            for name, prefixes in TITLE_ROLE_PREFIXES.items()
            if (title or "").startswith(prefixes)
        ),
        "helper_other",
    )


class Session(TypedDict):
    threadId: str
    harness: str
    members: list[str]
    t3: sqlite3.Row | None
    is_t3: bool
    model: str | None
    parent: str | None
    project: str | None
    title: str
    projectName: str | None
    root: str | None
    branch: str | None
    started: int
    ended: int | None
    updated: int
    role: str
    orchestrator: bool


def dashboard_sessions(
    db: sqlite3.Connection,
    scope: Scope,
    overlay: Path,
    focus: str | None = None,
) -> tuple[list[Session], dict[str, Session]]:
    _load_sessions(db, scope, overlay, dashboard=True, focus=focus)
    inventory = db.execute(
        f"""SELECT i.*,CASE WHEN i.active THEN {_latest_model("i.thread_id")} END AS model
        FROM inventory i ORDER BY updated_at_ms DESC,thread_id""",
        scope.params(),
    )
    groups: dict[str | tuple[str, str], list[sqlite3.Row]] = {}
    requested = None
    for row in inventory:
        tid, harness = row["thread_id"], row["harness"]
        native = row["native_session_id"]
        key = (harness, native) if native else tid
        groups.setdefault(key, []).append(row)
        if tid == focus or requested is None and focus is not None and native == focus:
            requested = key
    parents = {
        child: (parent, role)
        for child, parent, role in db.execute(
            "SELECT child_thread_id,parent_thread_id,role FROM delegation_links WHERE position=1"
        )
    }
    orchestrators = {
        row[0]
        for row in db.execute("SELECT DISTINCT parent_thread_id FROM delegation_links")
    }
    reviewed = (
        set()
        if focus is not None
        else {
            row[0]
            for row in db.execute(
                "SELECT thread_id FROM review_outcomes WHERE coalesce(started_at_ms,completed_at_ms,0)<=:end",
                scope.params(),
            )
        }
    )
    sessions, aliases = [], {}
    for key, members in groups.items():
        if focus is not None and key != requested:
            continue
        active = [row for row in members if row["active"]]
        eligible = active or (members if focus is not None else [])
        if not eligible:
            continue
        primary = next((row for row in eligible if not row["is_t3"]), eligible[0])
        t3 = next(
            (row for row in members if row["is_t3"] and row["active"]),
            next((row for row in members if row["is_t3"]), None),
        )
        meta = t3 if t3 is not None else primary
        tid, mid = primary["thread_id"], meta["thread_id"]
        parent, declared = parents.get(mid, parents.get(tid, (None, None)))
        parent = coalesce(parent, meta["parent_thread_id"], primary["parent_thread_id"])
        ids = [row["thread_id"] for row in members]
        project = coalesce(meta["project_key"], primary["project_key"])
        session = Session(
            threadId=tid,
            harness=primary["harness"],
            members=ids,
            t3=t3,
            is_t3=bool(primary["is_t3"]),
            model=base_model(coalesce(primary["model"], meta["model"])),
            parent=parent,
            project=project,
            title=(
                str(meta["title"] or "").strip()
                or str(primary["title"] or "").strip()
                or "Untitled thread"
            )[:180],
            projectName=coalesce(
                meta["project_name"], primary["project_name"], project
            ),
            root=coalesce(meta["workspace_root_hash"], primary["workspace_root_hash"]),
            branch=coalesce(meta["branch"], primary["branch"]),
            started=primary["started_at_ms"],
            ended=coalesce(primary["ended_at_ms"], meta["ended_at_ms"]),
            updated=max(primary["updated_at_ms"], meta["updated_at_ms"]),
            role=_session_role(
                (declared or "").strip().lower(),
                meta["title"],
                parent,
                meta["is_t3"],
                mid,
                not reviewed.isdisjoint(ids),
                dashboard=True,
            ),
            orchestrator=declared == "orchestrator"
            or any(rid in orchestrators for rid in ids),
        )
        sessions.append(session)
        aliases.update(dict.fromkeys(ids, session))
    sessions.sort(key=lambda row: (-row["updated"], row["threadId"]))
    db.execute("""CREATE TEMP TABLE sessions(thread_id TEXT PRIMARY KEY, is_t3, root_hash, project_key,
                 harness, native_session_id, sibling_id, worktree, strategy, trigger) WITHOUT ROWID""")
    db.executemany(
        "INSERT INTO sessions VALUES (?,?,?,?,?,NULL,NULL,?,?,?)",
        (
            (
                row["threadId"],
                row["is_t3"],
                row["root"],
                row["project"],
                row["harness"],
                t3["worktree_flag"] if t3 else 0,
                t3["worktree_strategy"] if t3 else None,
                t3["worktree_trigger"] if t3 else None,
            )
            for row in sessions
            for t3 in (row["t3"],)
        ),
    )
    db.execute(
        """CREATE TEMP TABLE cohort(thread_id TEXT PRIMARY KEY,is_t3) WITHOUT ROWID"""
    )
    db.executemany(
        "INSERT INTO cohort VALUES (?,?)",
        (
            (row["threadId"], row["is_t3"])
            for row in sessions
            if dashboard_matches(row, scope)
        ),
    )
    return sessions, aliases


def coalesce[T](*values: T | None) -> T | None:
    return next((value for value in values if value is not None), None)


def dashboard_matches(row: Session, scope: Scope) -> bool:
    return (
        (not scope.project or scope.project in (row["project"], row["projectName"]))
        and (not scope.harness or scope.harness == row["harness"])
        and (not scope.model or scope.model == row["model"])
    )


def thread_label(row: Session) -> Row:
    return {
        "threadId": row["threadId"],
        "title": row["title"],
        "projectName": row["projectName"],
        "model": row["model"],
        "harness": row["harness"],
    }


def stored_labels(db: sqlite3.Connection, ids: set[str]) -> dict[str, Row]:
    project = optional(db, "threads", "t.")("project_name")
    return {
        row["threadId"]: dict(row)
        for row in db.execute(
            f"""SELECT t.thread_id AS threadId, t.harness,
          substr(coalesce(nullif(trim(t.title),''),'Untitled thread'),1,180) AS title,
          coalesce({project},t.project_key) AS projectName,
          {_latest_model("t.thread_id", windowed=False)} AS model
          FROM json_each(?) j CROSS JOIN threads t ON t.thread_id=j.value""",
            (json.dumps(list(ids)),),
        )
    }
