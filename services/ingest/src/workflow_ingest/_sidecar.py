import os
import sqlite3
import stat
from pathlib import Path
from typing import Literal, NamedTuple

FILENAME = "transcripts.local.sqlite"

type Role = Literal["user", "assistant", "tool"]
type Kind = Literal["text", "result", "diff"]


class Message(NamedTuple):
    message_id: str
    thread_id: str
    span_id: str | None
    at_ms: int
    role: Role
    kind: Kind
    text: str


def connect(path: Path) -> sqlite3.Connection:
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    except FileExistsError:
        info = os.lstat(path)
        if not (
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
        ):
            raise ValueError(
                f"Transcript sidecar must be a regular 0600 file with one link: {path}"
            )
    else:
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    db = sqlite3.connect(path, timeout=60)
    try:
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS messages (
                message_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, span_id TEXT,
                at_ms INTEGER NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant','tool')),
                kind TEXT NOT NULL CHECK(kind IN ('text','result','diff')), text TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS messages_thread_at ON messages(thread_id, at_ms);
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                text, content='messages', content_rowid='rowid'
            );
            CREATE TRIGGER IF NOT EXISTS messages_insert AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, text) VALUES (new.rowid, new.text);
            END;
            CREATE TRIGGER IF NOT EXISTS messages_delete AFTER DELETE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
            END;
            CREATE TRIGGER IF NOT EXISTS messages_update AFTER UPDATE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.rowid, old.text);
                INSERT INTO messages_fts(rowid, text) VALUES (new.rowid, new.text);
            END;
            COMMIT;
        """)
        return db
    except BaseException:
        db.close()
        raise


def write(db: sqlite3.Connection, message: Message) -> None:
    db.execute(
        """INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(message_id) DO UPDATE SET thread_id=excluded.thread_id,
             span_id=excluded.span_id, at_ms=excluded.at_ms, role=excluded.role,
             kind=excluded.kind, text=excluded.text
           WHERE (thread_id, span_id, at_ms, role, kind, text) IS NOT
                 (excluded.thread_id, excluded.span_id, excluded.at_ms, excluded.role, excluded.kind, excluded.text)""",
        message,
    )
