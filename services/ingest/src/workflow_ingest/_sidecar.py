"""Private transcript collection with checkpoints independent of structural ingest."""

import os
import sqlite3
import stat
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path, PurePath

from . import _t3_queries as t3
from ._antigravity import _transcript_id, _transcripts
from ._config import Source
from ._files import decompress, lines, position, resume, signature
from ._jsonl import LogFile, claude_files, codex_files
from ._values import (
    Record,
    array,
    digest,
    encode,
    iso_ms,
    now_ms,
    obj,
    read_object,
    string,
)

FILENAME = "transcripts.local.sqlite"
_EXCERPT = 4_000
_DIFF = 8_000
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    thread_id TEXT NOT NULL,
    span_id TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL,
    role TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    kind TEXT NOT NULL,
    title TEXT,
    excerpt TEXT NOT NULL,
    diff_text TEXT,
    UNIQUE (source_id, thread_id, ts_ms, kind, span_id)
);
CREATE INDEX IF NOT EXISTS messages_thread_time ON messages(thread_id, ts_ms, id);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    title, excerpt, content='messages', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS messages_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, title, excerpt) VALUES (new.id, new.title, new.excerpt);
END;
CREATE TRIGGER IF NOT EXISTS messages_delete AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, title, excerpt)
    VALUES ('delete', old.id, old.title, old.excerpt);
END;
CREATE TRIGGER IF NOT EXISTS messages_update AFTER UPDATE ON messages
WHEN (old.id, old.title, old.excerpt) IS NOT (new.id, new.title, new.excerpt) BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, title, excerpt)
    VALUES ('delete', old.id, old.title, old.excerpt);
    INSERT INTO messages_fts(rowid, title, excerpt) VALUES (new.id, new.title, new.excerpt);
END;
CREATE TABLE IF NOT EXISTS sidecar_watermarks (
    source_id TEXT PRIMARY KEY,
    cursor_value TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL
);
COMMIT;
"""
_UPSERT = """
INSERT INTO messages(thread_id, span_id, source_id, role, ts_ms, kind, title, excerpt, diff_text)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(source_id, thread_id, ts_ms, kind, span_id) DO UPDATE SET
    role=excluded.role, title=excluded.title, excerpt=excluded.excerpt, diff_text=excluded.diff_text
WHERE (messages.role, messages.title, messages.excerpt, messages.diff_text)
   IS NOT (excluded.role, excluded.title, excluded.excerpt, excluded.diff_text)
"""


def sqlite_files(path: Path) -> tuple[Path, ...]:
    return tuple(
        path.with_name(path.name + suffix)
        for suffix in ("", "-wal", "-shm", "-journal")
    )


def _private_file(path: Path, *, create: bool = False) -> None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    except FileNotFoundError:
        if create:
            raise
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(
                f"Sidecar files must be owned by the ingest directory: {path}"
            )
        # A descriptor keeps chmod tied to the file that passed the ownership checks.
        os.chmod(fd, 0o600)
    finally:
        os.close(fd)


@contextmanager
def open_store(directory: Path) -> Generator[sqlite3.Connection]:
    path, *auxiliary = sqlite_files(directory / FILENAME)
    _private_file(path, create=True)
    for file in auxiliary:
        _private_file(file)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            db.execute("PRAGMA temp_store=MEMORY")
            db.executescript(_SCHEMA)
            yield db
    finally:
        for file in auxiliary:
            _private_file(file)


@dataclass(frozen=True)
class Message:
    thread: str
    span: str
    role: str
    at: int
    excerpt: str
    title: str | None = None
    diff: str | None = None

    def values(self, source_id: str) -> tuple[object, ...]:
        return (
            self.thread,
            self.span,
            source_id,
            self.role,
            self.at,
            "diff" if self.diff else "message",
            _bounded(self.title, _EXCERPT) if self.title else None,
            _bounded(self.excerpt, _EXCERPT),
            _bounded(self.diff, _DIFF) if self.diff else None,
        )


def _bounded(value: str, limit: int) -> str:
    return value[:limit].encode("utf-8", errors="replace").decode()


def _join(values: Iterable[str], limit: int) -> str:
    parts = []
    remaining = limit
    for value in values:
        parts.append(value[:remaining])
        remaining -= len(parts[-1]) + 1
        if remaining <= 0:
            break
    return "\n".join(parts)


def _text(content: object) -> str:
    if isinstance(content, str):
        return content[:_EXCERPT]
    return _join(
        (
            body
            for value in array(content)
            if (block := obj(value)).get("type")
            in ("text", "input_text", "output_text")
            and (body := string(block.get("text")))
        ),
        _EXCERPT,
    )


@dataclass(frozen=True)
class LogContext:
    source: str
    key: str
    state: Record

    def thread(self, native_id: str | None = None) -> str:
        return f"{self.source}:{native_id or self.key}"


def _change(old: str, new: str) -> str:
    # Bound the operands as well as the generated excerpt.
    return _join(
        unified_diff(
            old[:_DIFF].splitlines(),
            new[:_DIFF].splitlines(),
            fromfile="before",
            tofile="after",
            lineterm="",
        ),
        _DIFF,
    )


def _claude(record: Record, log: LogContext) -> Iterator[Message]:
    role, at = string(record.get("type")), iso_ms(record.get("timestamp"))
    if role not in ("user", "assistant") or at is None:
        return
    thread = log.thread(string(record.get("sessionId")))
    message = obj(record.get("message"))
    content = message.get("content")
    if body := _text(content):
        native = string(record.get("uuid")) or digest(body)
        pair = [string(message.get("id")), string(record.get("requestId"))]
        span = (
            digest([thread, "llm", pair if any(pair) else native])
            if role == "assistant"
            else digest([thread, role, native])
        )
        yield Message(thread, span, role, at, body)
    if role == "assistant":
        for value in array(content):
            tool = obj(value)
            name = string(tool.get("name"))
            if tool.get("type") != "tool_use" or name not in ("Edit", "Write"):
                continue
            args = obj(tool.get("input"))
            old, new = (
                (args.get("old_string"), args.get("new_string"))
                if name == "Edit"
                else ("", args.get("content"))
            )
            if (
                isinstance(old, str)
                and isinstance(new, str)
                and (patch := _change(old, new))
            ):
                path = PurePath(string(args.get("file_path")) or "").name
                title = f"{name} {path}".strip()
                span = digest([thread, "tool", string(tool.get("id")) or digest(args)])
                yield Message(thread, span, role, at, title, title, patch)


def _file_change(item: Record) -> str:
    changes = item.get("changes")
    return _join(
        (
            patch
            for value in (
                obj(changes).values() if isinstance(changes, dict) else array(changes)
            )
            if (patch := _file_patch(obj(value)))
        ),
        _DIFF,
    )


def _file_patch(change: Record) -> str:
    patch = (
        string(change.get("unified_diff"))
        or string(change.get("diffStr"))
        or string(change.get("diff"))
    )
    if patch:
        return patch
    content = string(change.get("content")) or ""
    if change.get("type") == "add":
        return _change("", content)
    return _change(content, "") if change.get("type") == "delete" else ""


def _codex(record: Record, log: LogContext) -> Iterator[Message]:
    kind, payload = record.get("type"), obj(record.get("payload"))
    if kind == "session_meta":
        log.state["session"] = string(payload.get("id")) or string(
            payload.get("session_id")
        )
    at = iso_ms(record.get("timestamp"))
    if at is None:
        return
    thread = log.thread(string(log.state.get("session")))
    if kind == "response_item" and payload.get("type") == "message":
        role = string(payload.get("role"))
        if role in ("user", "assistant") and (body := _text(payload.get("content"))):
            span = digest([thread, role, string(payload.get("id")) or digest(body)])
            yield Message(thread, span, role, at, body)
    elif kind == "response_item" and payload.get("type") in (
        "custom_tool_call",
        "function_call",
    ):
        if payload.get("name") != "apply_patch":
            return
        raw = payload.get("input", payload.get("arguments"))
        parsed = read_object(raw) if isinstance(raw, str) else obj(raw)
        patch = (
            string(parsed.get("patch"))
            or string(parsed.get("input"))
            or (string(raw) if not parsed else None)
        )
        if patch:
            native = string(payload.get("call_id")) or string(payload.get("id"))
            span = digest([thread, "tool", native or digest(patch)])
            yield Message(
                thread, span, "assistant", at, "apply_patch", "apply_patch", patch
            )
    elif kind == "event_msg" and payload.get("type") == "item_completed":
        item = obj(payload.get("item"))
        if item.get("type") in ("FileChange", "file_change") and (
            patch := _file_change(item)
        ):
            native = string(item.get("call_id")) or string(item.get("id"))
            span = digest([thread, "tool_substep", native or digest(patch)])
            yield Message(
                thread, span, "assistant", at, "FileChange", "FileChange", patch
            )


def _antigravity(record: Record, log: LogContext) -> Iterator[Message]:
    roles = {
        ("USER_EXPLICIT", "USER_INPUT"): "user",
        ("MODEL", "PLANNER_RESPONSE"): "assistant",
    }
    role = roles.get(
        (string(record.get("source")) or "", string(record.get("type")) or "")
    )
    at = iso_ms(record.get("created_at"))
    if role and at is not None and (body := _text(record.get("content"))):
        span = digest([log.thread(), role, record.get("step_index"), at])
        yield Message(log.thread(), span, role, at, body)


type Extractor = Callable[[Record, LogContext], Iterator[Message]]
type Writer = Callable[[Iterable[Message]], None]


def _antigravity_files(root: Path) -> Iterator[tuple[str | None, LogFile]]:
    try:
        transcripts = _transcripts(root) if root.is_dir() else {}
    except (FileNotFoundError, PermissionError):
        return
    for path, parts in sorted(transcripts.items()):
        native = _transcript_id(root, path)
        for part in sorted(parts):
            yield native, LogFile(part.relative_to(root).as_posix(), part)


def _log_records(
    file: LogFile,
    saved: Record,
    log: LogContext,
    extract: Extractor,
    write: Writer,
    *,
    replay: bool,
) -> Record:
    stamp = signature(file.path)
    if not replay and stamp == saved.get("stamp"):
        return saved
    compressed = file.path.suffix == ".zst"
    source = decompress(file.path) if compressed else file.path.open("rb")
    with source as stream:
        old_stamp = array(saved.get("stamp"))
        growing = (
            len(old_stamp) == len(stamp)
            and old_stamp[:2] == stamp[:2]
            and isinstance(old_stamp[2], int)
            and stamp[2] > old_stamp[2]
        )
        offset, index = (
            resume(stream, saved, stamp[2])
            if not replay and growing and not compressed
            else (0, 0)
        )
        if not compressed:
            stream.seek(offset)
        # A compacted rollout can keep its identity while dropping its header.
        log.state.update(obj(saved.get("state")))
        for raw in lines(
            stream,
            remaining=None if compressed else stamp[2] - offset,
            include_tail=True,
        ):
            record = read_object(raw)
            if not raw.endswith(b"\n") and not record:
                break
            write(extract(record, log))
            offset += len(raw)
            index += 1
        cursor = (
            {"stamp": stamp} if compressed else position(stream, offset, index, stamp)
        )
    return cursor | {"state": log.state}


def _logs(
    source_id: str,
    source: Source,
    path: Path,
    previous: Record,
    write: Writer,
    *,
    replay: bool,
) -> Record:
    extract: Extractor
    files: Iterable[tuple[str | None, LogFile]]
    if source.adapter == "claude_jsonl":
        extract, files = _claude, ((None, file) for file in claude_files(path))
    elif source.adapter == "codex_jsonl":
        extract, files = _codex, ((None, file) for file in codex_files(path))
    else:
        extract, files = _antigravity, _antigravity_files(path)
    current = previous.copy()
    for native, file in files:
        log = LogContext(source_id, native or file.key, {})
        try:
            current[file.key] = _log_records(
                file, obj(previous.get(file.key)), log, extract, write, replay=replay
            )
        except FileNotFoundError:
            # Rotated logs will be discovered at their replacement path on the next run.
            continue
    return current


class T3Transcript:
    def __init__(self, db: sqlite3.Connection, source: str):
        self.db = db
        self.source = source
        self.tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }

    def table(self, name: str, *legacy: str) -> str | None:
        return next(
            (
                table
                for table in (t3.PREFIX + name, name, *legacy)
                if table in self.tables
            ),
            None,
        )

    def columns(self, table: str) -> set[str]:
        return {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}

    def pruned_through(self) -> int | None:
        if (table := self.table("metadata")) and {
            "projection_name",
            "last_sequence",
        } <= self.columns(table):
            row = self.db.execute(
                f"SELECT last_sequence FROM {table} WHERE projection_name='event-log-pruned-through'"
            ).fetchone()
            return row[0] if row else None
        return None

    def message_query(self, table: str) -> str:
        columns = self.columns(table)
        body = "p.text" if "text" in columns else t3.text("text")
        threads = self.table("threads", "projection_threads")
        join = (
            f"LEFT JOIN {threads} t ON t.thread_id=p.thread_id"
            if threads and "title" in self.columns(threads)
            else ""
        )
        title = "t.title" if join else "NULL"
        items = self.table("turn_items")
        item_id = (
            f"""(SELECT i.turn_item_id FROM {items} i
            WHERE i.thread_id=p.thread_id AND i.type IN ('user_message','assistant_message')
              AND json_valid(i.payload_json) AND json_extract(i.payload_json,'$.messageId')=p.message_id
            ORDER BY i.turn_item_id LIMIT 1)"""
            if items
            else "NULL"
        )
        return f"""SELECT p.updated_at, p.thread_id, p.message_id, p.role, p.created_at,
                          {title}, {body}, {item_id}
                   FROM {table} p {join}
                   WHERE p.updated_at>=? AND p.role IN ('user','assistant')"""

    def messages(self, table: str, clock: str, write: Writer) -> str:
        for (
            updated,
            thread,
            native,
            role,
            created,
            title,
            body,
            item,
        ) in self.db.execute(self.message_query(table), (clock,)):
            clock = max(clock, updated)
            if (at := iso_ms(created)) is not None and (body := string(body)):
                span = digest(
                    [self.source, "turn_item" if item else "message", item or native]
                )
                write((Message(thread, span, role, at, body, string(title)),))
        return clock

    def items(self, table: str, clock: str, write: Writer, *, fallback: bool) -> str:
        kinds = (
            "('file_change','user_message','assistant_message')"
            if fallback
            else "('file_change')"
        )
        for updated, thread, native, kind, raw in self.db.execute(
            f"""SELECT updated_at, thread_id, turn_item_id, type, payload_json
                FROM {table} WHERE updated_at>=? AND type IN {kinds}""",
            (clock,),
        ):
            clock = max(clock, updated)
            payload = read_object(raw)
            at = next(
                (
                    value
                    for key in ("startedAt", "createdAt", "completedAt")
                    if (value := iso_ms(payload.get(key))) is not None
                ),
                iso_ms(updated),
            )
            if at is None:
                continue
            span = digest([self.source, "turn_item", native])
            if kind == "file_change":
                patch = string(payload.get("diffStr")) or _file_change(payload)
                title = (
                    string(payload.get("title"))
                    or string(payload.get("fileName"))
                    or "File change"
                )
                if patch:
                    write(
                        (Message(thread, span, "assistant", at, title, title, patch),)
                    )
            elif body := string(payload.get("text")):
                role = "user" if kind == "user_message" else "assistant"
                write(
                    (
                        Message(
                            thread, span, role, at, body, string(payload.get("title"))
                        ),
                    )
                )
        return clock


def _t3(source_id: str, path: Path, previous: Record, write: Writer) -> Record:
    identity = signature(path)[:2]
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        reader = T3Transcript(db, source_id)
        prune = reader.pruned_through()
        current: Record = {"file": identity, "prune": prune}
        if identity != previous.get("file") or prune != previous.get("prune"):
            previous = {}
        messages = reader.table("messages", "projection_thread_messages")
        items = reader.table("turn_items")
        if messages:
            clock = string(previous.get(messages)) or ""
            current[messages] = reader.messages(messages, clock, write)
        if items:
            clock = string(previous.get(items)) or ""
            current[items] = reader.items(
                items, clock, write, fallback=messages is None
            )
        return current


def collect(
    db: sqlite3.Connection,
    source_id: str,
    source: Source,
    *,
    since: int | None,
    replay: bool,
) -> None:
    path = source.path
    if path is None or source.adapter not in (
        "t3_sqlite",
        "claude_jsonl",
        "codex_jsonl",
        "antigravity_jsonl",
    ):
        return
    identity = [source.adapter, str(path)]
    db.execute("BEGIN IMMEDIATE")
    with db:
        row = db.execute(
            "SELECT cursor_value FROM sidecar_watermarks WHERE source_id=?",
            (source_id,),
        ).fetchone()
        saved = read_object(row[0]) if row else {}
        previous = obj(saved.get("cursor")) if saved.get("source") == identity else {}

        def write(messages: Iterable[Message]) -> None:
            db.executemany(
                _UPSERT,
                (
                    row.values(source_id)
                    for row in messages
                    if since is None or row.at >= since
                ),
            )

        rescan = replay or since is not None
        current = (
            _t3(source_id, path, {} if rescan else previous, write)
            if source.adapter == "t3_sqlite"
            else _logs(source_id, source, path, previous, write, replay=rescan)
        )
        if since is None:
            db.execute(
                """INSERT INTO sidecar_watermarks VALUES (?, ?, ?)
                   ON CONFLICT(source_id) DO UPDATE SET
                     cursor_value=excluded.cursor_value, updated_at_ms=excluded.updated_at_ms""",
                (source_id, encode({"source": identity, "cursor": current}), now_ms()),
            )
