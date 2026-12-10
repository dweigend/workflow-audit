"""Read-only Stage 1.5 cohorts and shared event facts from the ingest store."""

import json
import re
import sqlite3
import tomllib
from bisect import bisect_right
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from typing import TypedDict


@contextmanager
def read_database(path: Path) -> Generator[sqlite3.Connection]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        yield db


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
LEGACY_ERRORS = tuple(
    sha256(json.dumps(value).encode()).hexdigest()
    for value in ("tool_error", "error", "failed")
)
LLM_MODEL = "coalesce(nullif(s.executed_model, ''), nullif(s.requested_model, ''))"


@dataclass(frozen=True)
class Scope:
    start_ms: int
    end_ms: int
    project: str | None = None
    harness: str | None = None
    model: str | None = None

    def params(self) -> Row:
        return {"start": self.start_ms, "end": self.end_ms}


def rows(db: sqlite3.Connection, query: str, scope: Scope) -> list[Row]:
    return [dict(row) for row in db.execute(query, scope.params())]


PROVENANCE_NAMES = ("name", "basename", "path", "skill", "skillName", "id")


def _t3_sources(overlay: Path) -> set[str]:
    path = overlay / "config.toml"
    try:
        config = (
            tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        )
    except (OSError, ValueError):
        config = {}
    names = {
        source
        for source, entry in config.get("sources", {}).items()
        if entry.get("adapter") == "t3_sqlite"
    }
    return names | {"t3", "t3_sqlite"}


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
    focus: str | None,
) -> None:
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA mmap_size=2147483648")
    db.create_function("base_model", 1, base_model, deterministic=True)
    if not has_table(db, "review_outcomes"):
        _empty_view(
            db,
            "review_outcomes",
            "thread_id parent_thread_id reviewer_model verdict score_10 started_at_ms completed_at_ms",
        )
    sources = json.dumps(sorted(_t3_sources(overlay)))
    col = optional(db, "threads", "t.")
    native = f"""coalesce({col("native_session_id")},CASE WHEN t.harness='antigravity'
        AND t.thread_id GLOB 'antigravity:*' THEN substr(t.thread_id,13) END)"""
    metadata = ", ".join(
        f"{col(name)} AS {name}"
        for name in (
            "branch",
            "project_name",
            "workspace_root_hash",
            "worktree_strategy",
            "worktree_trigger",
        )
    )
    focused = (
        ""
        if focus is None
        else f"""AND (t.thread_id=:focus OR {native}=:focus OR {native}=(
        SELECT nullif({native},'') FROM threads t WHERE t.thread_id=:focus))"""
    )
    db.execute(
        f"""CREATE TEMP TABLE inventory AS
        SELECT t.thread_id,t.harness,t.project_key,t.parent_thread_id,{metadata},
               {native} AS native_session_id,
               t.title,t.worktree_flag,t.started_at_ms,t.ended_at_ms,t.updated_at_ms,
               (t.source_id IN (SELECT value FROM json_each(:sources))
                OR t.thread_id GLOB 'thread:delegated-task:*') AS is_t3,
               EXISTS(SELECT 1 FROM spans s WHERE s.thread_id=t.thread_id
                      AND s.started_at_ms BETWEEN :start AND :end) AS active
        FROM threads t WHERE t.started_at_ms<=:end {focused}""",
        scope.params() | {"focus": focus, "sources": sources},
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
        SELECT d.child_thread_id,d.parent_thread_id,d.role,row_number() OVER (PARTITION BY child_thread_id
            ORDER BY started_at_ms DESC,delegation_id DESC) AS position
        FROM delegations d WHERE (started_at_ms IS NULL OR started_at_ms<=:end) {linked}""",
        scope.params(),
    )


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
) -> None:
    if not has_table(db, "span_file_ops"):
        _empty_view(
            db,
            "span_file_ops",
            "thread_id span_id rel_path op lines_added lines_deleted",
        )
    # Start with the selected threads so a single trace never scans all file ops.
    threads = "sessions" if all_writers else "cohort"
    db.execute(
        f"""CREATE TEMP TABLE file_events AS
        SELECT f.thread_id,f.span_id,f.rel_path,f.op,f.lines_added,
               f.lines_deleted,s.started_at_ms AS at,s.duration_ms
        FROM {threads} c CROSS JOIN span_file_ops f ON c.thread_id=f.thread_id
        JOIN spans s ON s.span_id=f.span_id
        WHERE s.kind<>'checkpoint' AND s.started_at_ms BETWEEN :start AND :end""",
        scope.params(),
    )
    if all_writers:
        db.execute(
            f"CREATE INDEX file_edits_time ON file_events(thread_id,at) WHERE op IN {WRITES}"
        )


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

    def record(self, call: RepeatCall) -> tuple[str, str] | None:
        key = self._repeat_key(call)
        if key is None:
            return None
        previous = self.prior.get(key)
        self.prior[key] = call[1]
        return (key[0], previous) if previous is not None else None

    def _repeat_key(self, call: RepeatCall) -> RepeatKey | None:
        ended, span, tool, args, error, result, exit_code = call
        if not tool or not args:
            return None
        if error and error not in LEGACY_ERRORS:
            return "identical_error_retry", tool, args, error
        if (
            result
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


def repeat_signals(db: sqlite3.Connection, scope: Scope) -> list[tuple[str, str, str]]:
    files = tool_history(db)
    fields, repeats = repeat_fields(db)
    events = db.execute(
        f"""SELECT c.thread_id,s.started_at_ms+coalesce(s.duration_ms,0) AS at,
          s.span_id,{fields}
        FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
        WHERE s.started_at_ms BETWEEN :start AND :end
          AND s.kind IN ('tool','tool_substep') AND ({repeats})
        ORDER BY c.thread_id,at,s.span_id""",
        scope.params(),
    )
    events.row_factory = None
    signals = []
    for tid, group in groupby(events, key=lambda row: row[0]):
        history = files.get(tid) or ToolHistory()
        for _, *call in group:
            if match := history.record(tuple(call)):
                mode, prior = match
                signals.append((mode, call[0], call[1], prior))
    signals.sort(key=lambda item: (item[1], item[2]))
    signals.sort(key=lambda item: item[0], reverse=True)
    return [(mode, span, prior) for mode, _, span, prior in signals]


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


def _session_role(
    role: str | None,
    title: str | None,
    parent: str | None,
    is_t3: bool,
    thread_id: str,
    reviewed: bool,
) -> str:
    if reviewed:
        return "review"
    if role:
        return ROLE_NAMES.get(role, "helper_other")
    if not parent and not thread_id.startswith("thread:delegated-task:"):
        return "main_root"
    if not is_t3:
        return "helper_other"
    hint = re.match(
        r"^\[?(review|implementation|implement|research|compaction)\b",
        title or "",
        re.IGNORECASE | re.ASCII,
    )
    return ROLE_NAMES[hint[1].lower()] if hint else "helper_other"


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
    _load_sessions(db, scope, overlay, focus)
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
            ),
            orchestrator=declared == "orchestrator"
            or any(rid in orchestrators for rid in ids),
        )
        sessions.append(session)
        aliases.update(dict.fromkeys(ids, session))
    sessions.sort(key=lambda row: (-row["updated"], row["threadId"]))
    db.execute("""CREATE TEMP TABLE sessions(thread_id TEXT PRIMARY KEY, root_hash, project_key,
                 worktree, strategy, trigger) WITHOUT ROWID""")
    db.executemany(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?)",
        (
            (
                row["threadId"],
                row["root"],
                row["project"],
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
