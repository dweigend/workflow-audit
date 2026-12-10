import sqlite3
from json import dumps
from pathlib import Path

from .db import WRITES, Scope, load_sessions, read_only
from .tabs.graph import linked

_FLAGS = ("user", "assistant", "tool", "failed", "write", "truncated")
_FILE_FIELDS = ("toolName", "relPath", "linesAdded", "linesDeleted")


def _text(transcript, items, ids, cutoff):
    for mid, sid, at, role, kind, body in transcript.execute(
        """SELECT message_id,span_id,at_ms,role,kind,text FROM messages
           WHERE thread_id IN (SELECT value FROM json_each(?)) AND at_ms>=?
           ORDER BY at_ms,message_id""",
        (ids, cutoff),
    ):
        key = sid or mid
        item = items.get(key)
        if item is None:
            missing = dict.fromkeys((*_FILE_FIELDS, "contextTokens", "excerpt", "diff"))
            item = items[key] = dict(id=key, atMs=at, **missing)
            item.update(dict.fromkeys(_FLAGS, False))
        item[role] = True
        if kind == "diff":
            lines = body.splitlines()
            item["diff"] = "\n".join(lines[:30])
            item["truncated"] = item["truncated"] or len(lines) > 30
        else:
            item["excerpt"] = body[:600]
            item["truncated"] = item["truncated"] or len(body) > 600


def load(db: sqlite3.Connection, data_dir: Path, overlay: Path, thread: str):
    row = db.execute(
        "SELECT canonical_thread_id FROM threads WHERE thread_id=?", (thread,)
    ).fetchone()
    scope = Scope("all")
    sessions = load_sessions(db, scope, overlay) if row else {}
    if row is None or row[0] not in sessions:
        return {"unavailable": {"noThread": True}}
    session = sessions[tid := row[0]]
    rows = db.execute(
        f"""SELECT s.span_id AS id,s.started_at_ms AS atMs,s.tool_name AS toolName,
              s.kind IN ('user','user_message') AS user,
              s.kind IN ('assistant','assistant_message','llm') AS assistant,
              s.kind IN ('tool','tool_substep') AS tool,
              coalesce(s.exit_code,0)<>0 OR coalesce(s.error_hash,'')<>'' AS failed,
              f.op_id IS NOT NULL AS write,f.rel_path AS relPath,f.lines_added AS linesAdded,
              f.lines_deleted AS linesDeleted,s.context_tokens AS contextTokens,
              NULL AS excerpt,NULL AS diff,0 AS truncated
            FROM threads t CROSS JOIN spans s ON s.thread_id=t.thread_id
            LEFT JOIN span_file_ops f ON f.op_id=(SELECT op_id FROM span_file_ops
              WHERE span_id=s.span_id AND op IN {WRITES} ORDER BY rel_path,op_id LIMIT 1)
            WHERE t.canonical_thread_id=? AND (f.op_id IS NOT NULL OR s.kind IN
              ('user','user_message','assistant','assistant_message','tool','tool_substep','llm'))
            ORDER BY atMs DESC,id DESC LIMIT 201""",
        (tid,),
    ).fetchall()
    items = {r["id"]: dict(r) | {k: bool(r[k]) for k in _FLAGS} for r in rows}
    if sidecar := (path := data_dir / "transcripts.local.sqlite").is_file():
        ids = db.execute(
            "SELECT thread_id FROM threads WHERE canonical_thread_id=?", (tid,)
        )
        with read_only(path) as transcript:
            cutoff = rows[-1]["atMs"] if len(rows) == 201 else 0
            _text(transcript, items, dumps([r[0] for r in ids]), cutoff)
    ordered = sorted(items.values(), key=lambda item: (item["atMs"], item["id"]))
    return {
        **session.label(),
        "harness": session.harness,
        "model": session.model or "",
        "startedAtMs": session.started,
        "endedAtMs": session.ended,
        "sidecar": sidecar,
        "capped": len(ordered) > 200,
        "linked": linked(db, scope.end_ms, sessions, tid),
        "items": ordered[-200:],
    }
