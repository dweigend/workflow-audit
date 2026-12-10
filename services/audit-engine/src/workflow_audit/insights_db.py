"""Read-only Stage 1.5 cohorts and shared event facts from the ingest store."""

import json
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import groupby
from typing import TypedDict

from .db import Scope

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


def rows(db: sqlite3.Connection, query: str, scope: Scope) -> list[Row]:
    return [dict(row) for row in db.execute(query, scope.params())]


def optional(db: sqlite3.Connection, table: str, prefix: str = ""):
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    return lambda name: f"{prefix}{name}" if name in columns else "NULL"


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
