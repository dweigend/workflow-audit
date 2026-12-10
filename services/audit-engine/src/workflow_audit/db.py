import re
import sqlite3
import time
import tomllib
from collections import Counter
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

WRITES = "('create','write','edit','delete')"
TOKENS = """coalesce(input_tokens,0)+coalesce(output_tokens,0)+coalesce(cache_write_tokens,0)
         + CASE WHEN input_includes_cache=1 THEN 0 ELSE coalesce(cache_read_tokens,0) END"""
WINDOWS = {"24h": 86_400_000, "7d": 7 * 86_400_000, "30d": 30 * 86_400_000, "all": 0}
_PROJECT_TABLES = (
    "orchestration_v2_projection_projects",
    "projects",
    "projection_projects",
)


@dataclass(frozen=True)
class Scope:
    window: str
    end_ms: int = field(default_factory=lambda: time.time_ns() // 1_000_000)
    project: str | None = None
    harness: str | None = None
    model: str | None = None

    @property
    def start_ms(self) -> int:
        return 0 if self.window == "all" else max(0, self.end_ms - WINDOWS[self.window])

    def params(self) -> dict[str, int]:
        return {"start": self.start_ms, "end": self.end_ms}

    def wire(self) -> dict[str, int]:
        return {"startMs": self.start_ms, "endMs": self.end_ms}

    def matches(self, session: "Session") -> bool:
        return (
            (self.project is None or self.project == session.project)
            and (self.harness is None or self.harness == session.harness)
            and (self.model is None or self.model == session.model)
        )


class StoreUnavailable(Exception):
    pass


@contextmanager
def read_only(path: Path) -> Generator[sqlite3.Connection]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        yield db


@contextmanager
def read_database(data_dir: Path) -> Generator[sqlite3.Connection]:
    path = data_dir / "ingest.sqlite"
    if not path.is_file():
        raise StoreUnavailable("noStore")
    with read_only(path) as db:
        version = None
        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='schema_meta'"
        ).fetchone():
            version = db.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
        if version is None or version[0] != "2":
            raise StoreUnavailable("backfillRequired")
        yield db


def _project_titles(overlay: Path) -> dict[tuple[str, str], str]:
    path = overlay / "config.toml"
    if not path.is_file():
        return {}
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    sources = raw.get("sources", {})
    if not isinstance(sources, dict):
        return {}
    titles = {}
    for key, source in sources.items():
        if (
            not isinstance(source, dict)
            or source.get("adapter") != "t3_sqlite"
            or source.get("enabled") is False
            or not isinstance(source.get("path"), str)
        ):
            continue
        try:
            with read_only(overlay / Path(source["path"]).expanduser()) as db:
                tables = {
                    row[0] for row in db.execute("SELECT name FROM sqlite_schema")
                }
                table = next((name for name in _PROJECT_TABLES if name in tables), None)
                if table is None:
                    continue
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                label = next(
                    (name for name in ("title", "name") if name in columns), None
                )
                if label and "project_id" in columns:
                    titles.update(
                        ((key, project), title)
                        for project, title in db.execute(
                            f"SELECT project_id,{label} FROM {table}"
                        )
                        if project and title
                    )
        except (OSError, sqlite3.Error):
            # Stored labels remain available when the source database is offline.
            continue
    return titles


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


@dataclass
class Session:
    thread_id: str
    harness: str
    title: str = ""
    project: str | None = None
    project_name: str = ""
    model: str | None = None
    active: bool = False
    started: int = 0
    ended: int | None = None
    worktree: bool = False
    repo: str | None = None
    branch: str = ""

    def label(self) -> dict[str, str]:
        return {
            "threadId": self.thread_id,
            "title": self.title or "Untitled thread",
            "projectName": self.project_name or self.project or "",
        }


def load_sessions(
    db: sqlite3.Connection, scope: Scope, overlay: Path
) -> dict[str, Session]:
    titles = _project_titles(overlay)
    sessions: dict[str, Session] = {}
    model = "coalesce(nullif(s.executed_model,''),nullif(s.requested_model,''))"
    for row in db.execute(
        f"""SELECT t.*,
              (SELECT {model} FROM spans s
               WHERE s.thread_id=t.thread_id AND s.kind='llm'
                 AND s.started_at_ms<=:end AND {model} IS NOT NULL
               ORDER BY s.started_at_ms DESC,s.span_id DESC LIMIT 1) AS model,
              (t.started_at_ms>=:start OR t.updated_at_ms BETWEEN :start AND :end
               OR EXISTS(SELECT 1 FROM spans s WHERE s.thread_id=t.thread_id
                         AND s.started_at_ms BETWEEN :start AND :end)) AS active
            FROM threads t WHERE t.started_at_ms<=:end
            ORDER BY (t.thread_id=t.canonical_thread_id) DESC,
                     t.updated_at_ms DESC,t.thread_id""",
        scope.params(),
    ):
        tid = row["canonical_thread_id"]
        session = sessions.get(tid)
        if session is None:
            ended = row["ended_at_ms"]
            session = sessions[tid] = Session(
                tid,
                row["harness"],
                started=row["started_at_ms"],
                ended=ended if ended is not None and ended <= scope.end_ms else None,
            )
        session.started = min(session.started, row["started_at_ms"])
        session.worktree |= bool(row["worktree_flag"])
        session.repo = session.repo or row["repo_key"]
        session.branch = session.branch or row["branch"] or ""
        session.title = session.title or (row["title"] or "").strip()[:180]
        session.model = session.model or base_model(row["model"])
        session.active |= bool(row["active"])
        project = row["project_key"]
        if project and (session.project is None or session.project == project):
            session.project = project
            session.project_name = (
                session.project_name
                or titles.get((row["source_id"], project))
                or row["project_name"]
                or ""
            )
    return sessions


def filters(
    db: sqlite3.Connection, scope: Scope, data_dir: Path, overlay: Path
) -> dict[str, object]:
    active = [s for s in load_sessions(db, scope, overlay).values() if s.active]
    projects = Counter(s.project for s in active if s.project)
    project_names = {s.project: s.project_name for s in active if s.project_name}
    return {
        "window": scope.wire(),
        "threads": sum(scope.matches(s) for s in active),
        "lastIngestMs": db.execute(
            "SELECT coalesce(max(updated_at_ms),0) FROM watermarks"
        ).fetchone()[0],
        "sidecar": (data_dir / "transcripts.local.sqlite").is_file(),
        "projects": [
            {"key": key, "name": project_names.get(key, key), "threads": count}
            for key, count in sorted(projects.items())
        ],
        "harnesses": [
            {"key": key, "threads": count}
            for key, count in sorted(
                Counter(s.harness for s in active if s.harness).items()
            )
        ],
        "models": [
            {"key": key, "threads": count}
            for key, count in sorted(
                Counter(s.model for s in active if s.model).items()
            )
        ],
    }
