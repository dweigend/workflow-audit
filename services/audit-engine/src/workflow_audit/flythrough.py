"""Read local transcript excerpts for a structural thread and its native aliases."""

import json
import re
import sqlite3
from pathlib import Path
from typing import TypedDict

from .ingest import _read_transaction

DEFAULT_LIMIT = 80


class Item(TypedDict):
    id: int
    threadId: str
    spanId: str
    role: str
    tsMs: int
    kind: str
    title: str | None
    excerpt: str
    diffText: str | None
    hasDiff: bool


class Flythrough(TypedDict):
    localSidecar: bool
    threadId: str
    query: str | None
    matchCount: int
    items: list[Item]


def _aliases(db: sqlite3.Connection, thread_id: str) -> set[str]:
    aliases = {thread_id}
    columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
    if not {"native_session_id", "harness", "updated_at_ms"} <= columns:
        return aliases
    for tid, native in db.execute(
        """WITH focus AS (
               SELECT thread_id, native_session_id, harness FROM threads
               WHERE thread_id=:id OR native_session_id=:id
               ORDER BY (thread_id=:id) DESC, updated_at_ms DESC, thread_id LIMIT 1
           )
           SELECT t.thread_id, t.native_session_id
           FROM focus f JOIN threads t ON t.thread_id=f.thread_id
                OR (t.native_session_id=f.native_session_id AND t.harness=f.harness)""",
        {"id": thread_id},
    ):
        aliases.add(tid)
        if native:
            aliases.add(native)
    return aliases


def _thread_ids(
    data_dir: Path, thread_id: str, ingest: sqlite3.Connection | None
) -> set[str]:
    try:
        if ingest is not None:
            return _aliases(ingest, thread_id)
        with _read_transaction(data_dir / "ingest.sqlite") as db:
            return _aliases(db, thread_id)
    except (OSError, sqlite3.Error):
        return {thread_id}


def _item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        threadId=row["thread_id"],
        spanId=row["span_id"],
        role=row["role"],
        tsMs=row["ts_ms"],
        kind=row["kind"],
        title=row["title"],
        excerpt=row["excerpt"],
        diffText=row["diff_text"],
        hasDiff=bool(row["diff_text"]),
    )


def _read_items(
    db: sqlite3.Connection, aliases: set[str], query: str | None, limit: int
) -> tuple[int, list[Item]]:
    db.row_factory = sqlite3.Row
    source = (
        "FROM messages m WHERE m.thread_id IN (SELECT value FROM json_each(:aliases))"
    )
    if query is not None:
        source += " AND m.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH :query)"
    params = {"aliases": json.dumps(sorted(aliases)), "query": query, "limit": limit}
    try:
        count = db.execute(f"SELECT count(*) {source}", params).fetchone()[0]
    except sqlite3.OperationalError as error:
        message = str(error)
        if (
            query is not None
            and message.startswith(("fts5:", "unterminated string", "no such column:"))
            and not message.startswith("no such column: m.")
        ):
            raise ValueError(f"Invalid FTS5 query ({error})") from error
        raise
    rows = db.execute(
        f"""SELECT m.id, m.thread_id, m.span_id, m.role, m.ts_ms, m.kind, m.title,
                   m.excerpt, m.diff_text
            {source} ORDER BY m.ts_ms DESC, m.id DESC LIMIT :limit""",
        params,
    ).fetchall()
    return count, [_item(row) for row in reversed(rows)]


def read_flythrough(
    data_dir: Path,
    thread_id: str,
    *,
    query: str | None = None,
    limit: int = DEFAULT_LIMIT,
    ingest: sqlite3.Connection | None = None,
) -> Flythrough:
    query = (query or "").strip() or None
    result = Flythrough(
        localSidecar=False, threadId=thread_id, query=query, matchCount=0, items=[]
    )
    path = data_dir / "transcripts.local.sqlite"
    try:
        if path.is_symlink() or not path.is_file():
            return result
        with _read_transaction(path) as db:
            db.execute("PRAGMA temp_store=MEMORY")
            aliases = _thread_ids(data_dir, thread_id, ingest)
            count, items = _read_items(db, aliases, query, limit)
    except (OSError, sqlite3.Error):
        return result
    return result | Flythrough(
        localSidecar=True,
        threadId=thread_id,
        query=query,
        matchCount=count,
        items=items,
    )


def _fenced(body: str, language: str = "") -> str:
    length = max((len(run) for run in re.findall(r"~+", body)), default=0)
    fence = "~" * max(3, length + 1)
    return f"{fence}{language}\n{body}\n{fence}"


def markdown(report: Flythrough) -> str:
    if not report["localSidecar"]:
        return "Local transcript sidecar unavailable."
    sections = [f"# Flythrough · {report['matchCount']} matches"]
    for item in report["items"]:
        sections.extend(
            (f"## {item['role']} · {item['tsMs']}", _fenced(item["excerpt"]))
        )
        if diff := item["diffText"]:
            sections.append(_fenced(diff, "diff"))
    return "\n\n".join(sections)
