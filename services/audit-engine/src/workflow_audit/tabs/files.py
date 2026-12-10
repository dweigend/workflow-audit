import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from typing import NamedTuple

from ..db import Scope, Session, load_sessions
from ..stats import wilson

_EXCLUDED = ("lock", "generated", "assets")
_BASKET_CLASSES = {"prod", "test"}
_MINUTE = 60_000
_LEGACY_ERRORS = tuple(
    sha256(json.dumps(value).encode()).hexdigest()
    for value in ("tool_error", "error", "failed")
)


class Write(NamedTuple):
    thread: str
    source_thread: str
    path: str
    file_class: str
    at: int
    ordinal: int
    net: int | None
    gross: int | None


def _writes(
    db: sqlite3.Connection, scope: Scope, selected: dict[str, Session]
) -> Iterable[Write]:
    rows = db.execute(
        """WITH edits AS (
             SELECT t.canonical_thread_id AS thread,f.thread_id,f.rel_path,
               CASE WHEN f.file_class IN ('lock','generated','assets') THEN f.file_class
                    WHEN f.rel_path GLOB '$*' OR f.rel_path IN ('','.','..') THEN 'external'
                    ELSE f.file_class END AS file_class,
               s.started_at_ms+coalesce(s.duration_ms,0) AS at,s.span_id,
               CASE WHEN count(*)=1 THEN f.lines_added-f.lines_deleted END AS net,
               CASE WHEN count(*)=1 THEN f.lines_added+f.lines_deleted END AS gross
             FROM threads t CROSS JOIN span_file_ops f ON f.thread_id=t.thread_id
             JOIN spans s ON s.span_id=f.span_id AND s.thread_id=f.thread_id
             WHERE t.canonical_thread_id IN (SELECT value FROM json_each(:threads))
               AND t.thread_id=t.canonical_thread_id
               AND f.op IN ('create','write','edit','delete') AND s.kind<>'checkpoint'
               AND coalesce(s.error_hash,'')='' AND coalesce(s.exit_code,0)=0
               AND s.started_at_ms+coalesce(s.duration_ms,0)<=:end
             GROUP BY f.thread_id,s.span_id,f.rel_path
           ), ranked AS (
             SELECT *,count(*) FILTER (WHERE file_class NOT IN ('lock','generated','assets')) OVER (
               PARTITION BY thread,rel_path ORDER BY at,span_id ROWS UNBOUNDED PRECEDING
             ) AS ordinal FROM edits
           )
           SELECT thread,thread_id,rel_path,file_class,at,ordinal,net,gross
           FROM ranked WHERE at>=:start""",
        {**scope.params(), "threads": json.dumps(list(selected))},
    )
    return map(Write._make, rows)


def _phases(
    db: sqlite3.Connection, scope: Scope, deep: list[Write]
) -> tuple[dict[str, list[tuple[int, int]]], dict[str, list[int]]]:
    reviews: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in db.execute(
        """SELECT t.canonical_thread_id,r.verdict,r.started_at_ms,r.completed_at_ms
           FROM review_outcomes r JOIN threads t ON t.thread_id=r.parent_thread_id
           WHERE r.started_at_ms<=:end OR r.started_at_ms IS NULL""",
        scope.params(),
    ):
        reviews[row[0]].append(row)
    blockers = {}
    for thread, rows in reviews.items():
        starts = sorted(row[2] for row in rows if row[2] is not None)
        windows = []
        for _, verdict, _, at in rows:
            if verdict != "blocker" or at is None:
                continue
            next_review = bisect_right(starts, at)
            end = at + 60 * _MINUTE
            if next_review < len(starts):
                end = min(end, starts[next_review])
            windows.append((at, end))
        blockers[thread] = sorted(windows)

    retries: dict[str, list[int]] = defaultdict(list)
    # Exact error retries use the original tool stream and completion clock.
    for thread, at in db.execute(
        """WITH calls AS (
             SELECT s.thread_id,s.started_at_ms+coalesce(s.duration_ms,0) AS at,
               row_number() OVER (
                 PARTITION BY s.thread_id,s.tool_name,s.tool_args_hash,s.error_hash
                 ORDER BY s.started_at_ms+coalesce(s.duration_ms,0),s.span_id
               ) AS occurrence
             FROM json_each(:threads) j CROSS JOIN spans s ON s.thread_id=j.value
             WHERE s.kind='tool' AND s.started_at_ms<=:end AND s.tool_name<>''
               AND s.tool_args_hash<>'' AND s.error_hash<>''
               AND s.error_hash NOT IN (SELECT value FROM json_each(:legacy))
           )
           SELECT thread_id,at FROM calls
           WHERE occurrence>1 AND at>=:start-:retry_ms AND at<:end ORDER BY at""",
        {
            **scope.params(),
            "threads": json.dumps(sorted({w.source_thread for w in deep})),
            "legacy": json.dumps(_LEGACY_ERRORS),
            "retry_ms": 10 * _MINUTE,
        },
    ):
        retries[thread].append(at)
    return blockers, retries


def _timed(w: Write, blockers: list[tuple[int, int]], retries: list[int]) -> bool:
    prior = bisect_left(blockers, (w.at, 0))
    retry = bisect_left(retries, w.at)
    return (prior > 0 and w.at < blockers[prior - 1][1]) or (
        retry > 0 and w.at - retries[retry - 1] <= 10 * _MINUTE
    )


def _session(
    label: Session, writes: list[Write], timed_net: int
) -> tuple[dict[str, object], int]:
    n, f = len(writes), len({w.path for w in writes})
    measured = [w for w in writes if w.net is not None]
    gross = sum(w.gross or 0 for w in measured)
    net = sum(w.net or 0 for w in measured)
    share = (n - f) / n
    deep = max(0, sum(w.net or 0 for w in measured if w.ordinal >= 3))
    evaluable = len(measured) * 5 >= n * 4 and gross >= 20
    return dict(
        label.label(),
        writeEvents=n,
        distinctPaths=f,
        repeatEditShare=share,
        netLoc=net if measured else None,
        grossLoc=gross if measured else None,
        deepGrowthLoc=deep if measured else None,
        concentrated=evaluable and f <= 3 and share <= 0.25 and net >= 20,
        repeatGrowth=evaluable
        and n >= 5
        and share >= 0.50
        and max(w.ordinal for w in writes) >= 3
        and deep >= 20
        and deep * 10 >= gross,
        afterBlockerOrRetry=timed_net > 0,
        insufficient=not evaluable,
    ), len(measured)


def _magnet(
    writes: list[Write], sessions: dict[str, Session]
) -> tuple[tuple[int, int, str, str], dict[str, object]]:
    last = max(writes, key=lambda w: (w.at, w.thread))
    measured = [w.net for w in writes if w.net is not None]
    deep_writes = sum(w.ordinal >= 3 for w in writes)
    growth = max(0, sum(w.net or 0 for w in writes if w.ordinal >= 3))
    return (-growth, -deep_writes, last.path, last.thread), {
        "relPath": last.path,
        "projectName": sessions[last.thread].label()["projectName"],
        "fileClass": last.file_class,
        "sessions": len({w.thread for w in writes}),
        "writeEvents": len(writes),
        "deepWrites": deep_writes,
        "deepGrowthLoc": growth if measured else None,
        "netLoc": sum(measured) if measured else None,
        "lastWriteMs": last.at,
        "threadId": last.thread,
    }


def _coupling(
    baskets: dict[tuple[bool, str, str], set[str]],
    names: dict[tuple[bool, str], str],
) -> list[dict[str, object]]:
    counts: Counter[tuple[bool, str, str]] = Counter()
    pairs: Counter[tuple[bool, str, str, str]] = Counter()
    for (commit, workspace, _), paths in baskets.items():
        if len(paths) > 50:
            continue
        counts.update((commit, workspace, path) for path in paths)
        pairs.update(
            (commit, workspace, a, b) for a, b in combinations(sorted(paths), 2)
        )
    ranked = []
    for (commit, workspace, a, b), shared in pairs.items():
        if shared < 2:
            continue
        na, nb = counts[commit, workspace, a], counts[commit, workspace, b]
        jaccard = shared / (na + nb - shared)
        ranked.append((-shared, -jaccard, workspace, a, b, commit, na, nb))
    return [
        {
            "fileA": a,
            "fileB": b,
            "projectName": names[commit, workspace],
            "sharedBaskets": -shared,
            "basketsA": na,
            "basketsB": nb,
            "jaccard": -jaccard,
            "commitGrain": commit,
        }
        for shared, jaccard, workspace, a, b, commit, na, nb in sorted(ranked)[:30]
    ]


def _inventory(db: sqlite3.Connection, sessions: dict[str, Session]):
    workspaces: dict[str, str] = {}
    git_projects: dict[str, Session] = {}
    for tid, repo, root in db.execute(
        """SELECT canonical_thread_id,repo_key,workspace_root_hash FROM threads
           ORDER BY thread_id<>canonical_thread_id,thread_id"""
    ):
        if (session := sessions.get(tid)) is None:
            continue
        if key := session.project or repo or root:
            workspaces.setdefault(tid, key)
        for key in (repo, root):
            if key and session.project:
                git_projects.setdefault(key, session)
    return workspaces, git_projects


def load(db: sqlite3.Connection, scope: Scope, overlay: Path) -> dict[str, object]:
    sessions = load_sessions(db, scope, overlay)
    selected = {tid: s for tid, s in sessions.items() if scope.matches(s)}
    workspaces, git_projects = _inventory(db, sessions)
    excluded = dict.fromkeys(_EXCLUDED, 0)
    production: dict[str, list[Write]] = defaultdict(list)
    files: dict[tuple[str, str], list[Write]] = defaultdict(list)
    baskets: dict[tuple[bool, str, str], set[str]] = defaultdict(set)
    names = {}
    for w in _writes(db, scope, selected):
        if w.file_class in excluded:
            excluded[w.file_class] += 1
            continue
        workspace = workspaces.get(w.thread, w.thread)
        files[workspace, w.path].append(w)
        if w.file_class == "prod":
            production[w.thread].append(w)
        if w.file_class in _BASKET_CLASSES:
            baskets[False, workspace, w.thread].add(w.path)
            names[False, workspace] = selected[w.thread].label()["projectName"]

    # Git has repository provenance but no harness or model attribution.
    if scope.harness is None and scope.model is None:
        for repo, root, sha, path in db.execute(
            """SELECT c.repo_key,c.repo_root_hash,c.commit_sha,f.rel_path
               FROM git_commits c JOIN git_commit_files f USING(repo_key,commit_sha)
               WHERE c.committed_at_ms BETWEEN :start AND :end
                 AND f.file_class IN ('prod','test')""",
            scope.params(),
        ):
            project = git_projects.get(root) or git_projects.get(repo)
            if scope.project is None or (project and scope.project == project.project):
                baskets[True, repo, sha].add(path)
                names[True, repo] = project.label()["projectName"] if project else repo

    deep = [w for ws in production.values() for w in ws if w.ordinal >= 3 and w.net]
    blockers, retries = _phases(db, scope, deep)
    timed_net: Counter[str] = Counter()
    for w in deep:
        if _timed(w, blockers.get(w.thread, []), retries.get(w.source_thread, [])):
            timed_net[w.thread] += w.net or 0

    rows = []
    measured = evaluable = repeat_eligible = concentrated = repeated = corroborated = 0
    write_events = sum(map(len, production.values()))
    for tid, writes in production.items():
        row, known = _session(selected[tid], writes, timed_net[tid])
        rows.append((max(w.at for w in writes), tid, row))
        measured += known
        evaluable += not row["insufficient"]
        repeat_eligible += not row["insufficient"] and len(writes) >= 5
        concentrated += bool(row["concentrated"])
        repeated += bool(row["repeatGrowth"])
        corroborated += bool(row["repeatGrowth"] and row["afterBlockerOrRetry"])
    magnets = [_magnet(writes, selected) for writes in files.values()]
    magnets.sort(key=lambda magnet: magnet[0])
    return {
        "window": scope.wire(),
        "coverage": {
            "sessions": len(rows),
            "evaluable": evaluable,
            "locCoverage": measured / write_events if write_events else None,
            "writeEvents": write_events,
            "excluded": excluded,
        },
        "concentrated": wilson(concentrated, evaluable),
        "repeatGrowth": wilson(repeated, repeat_eligible),
        "corroborated": corroborated,
        "sessions": [row for _, _, row in sorted(rows, reverse=True)[:500]],
        "magnets": [row for _, row in magnets[:20]],
        "coupling": _coupling(baskets, names),
    }
