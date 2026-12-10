import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from heapq import nsmallest
from pathlib import Path

from ..db import WRITES, Scope, load_sessions

_GAP = 300_000
_HOUR = 3_600_000


@dataclass
class Burst:
    thread: str
    repo: str
    start: int
    end: int
    paths: set[str] = field(default_factory=set)
    writes: int = 0
    overlap: bool = False
    same_file: bool = False


def _activity(db, scope, selected):
    bursts: list[Burst] = []
    current: dict[tuple[str, str], Burst] = {}
    writers: set[str] = set()
    for tid, repo, path, at in db.execute(
        f"""SELECT t.canonical_thread_id,t.repo_key,f.rel_path,
                   s.started_at_ms+coalesce(s.duration_ms,0) AS at
            FROM span_file_ops f JOIN spans s USING(span_id)
            JOIN threads t ON t.thread_id=f.thread_id
            WHERE f.op IN {WRITES} AND s.kind<>'checkpoint'
              AND coalesce(s.exit_code,0)=0 AND coalesce(s.error_hash,'')=''
              AND at<=:end
            ORDER BY at,s.span_id,f.op_id""",
        scope.params(),
    ):
        if tid not in selected:
            continue
        writers.add(tid)
        if at < scope.start_ms:
            continue
        key = (tid, repo or selected[tid].repo or "")
        burst = current.get(key)
        if burst is None or at - burst.end >= _GAP:
            burst = current[key] = Burst(tid, key[1], at, at)
            bursts.append(burst)
        burst.end = at
        burst.writes += 1
        burst.paths.add(path)
    return bursts, writers


def _overlaps(bursts, repo_names):
    recent: dict[str, list[Burst]] = defaultdict(list)

    def pairs():
        for b in bursts:
            if not b.repo:
                continue
            neighbors = recent[b.repo] = [
                a for a in recent[b.repo] if b.start - a.end < _GAP
            ]
            for a in neighbors:
                if a.thread == b.thread:
                    continue
                a.overlap = b.overlap = True
                same = a.paths & b.paths
                a.same_file |= bool(same)
                b.same_file |= bool(same)
                yield {
                    "repoName": repo_names.get(b.repo, b.repo),
                    "startMs": min(a.end, b.start),
                    "endMs": max(b.start, min(a.end, b.end)),
                    "threadA": a.thread,
                    "threadB": b.thread,
                    "laneA": a.thread,
                    "laneB": b.thread,
                    "sameFiles": sorted(same),
                }
            neighbors.append(b)

    return nsmallest(30, pairs(), key=lambda row: (not row["sameFiles"], -row["endMs"]))


def _zombies(db, scope, sessions, repo_names, cutoff):
    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for row in db.execute(
        f"""SELECT g.*,t.canonical_thread_id,
              (SELECT max(s.started_at_ms+coalesce(s.duration_ms,0))
               FROM span_file_ops f JOIN spans s USING(span_id)
               WHERE f.thread_id=t.thread_id AND f.op IN {WRITES} AND s.kind<>'checkpoint'
                 AND coalesce(s.exit_code,0)=0 AND coalesce(s.error_hash,'')=''
                 AND s.started_at_ms+coalesce(s.duration_ms,0)<=:end) AS last_write
            FROM git_worktrees g LEFT JOIN threads t
              ON t.repo_key=g.repo_key AND t.workspace_root_hash=g.worktree_key
                AND t.started_at_ms<=:end
            WHERE g.removed_at_ms IS NULL AND g.first_seen_ms<=:end
            ORDER BY t.updated_at_ms DESC,t.thread_id""",
        scope.params(),
    ):
        groups[row["repo_key"], row["worktree_key"]].append(row)
    zombies = []
    for (repo, _), group in groups.items():
        first = group[0]
        owners = [
            sessions[r["canonical_thread_id"]]
            for r in group
            if r["canonical_thread_id"] in sessions
            and scope.matches(sessions[r["canonical_thread_id"]])
        ]
        if not owners and (
            scope.harness or scope.model or (scope.project and repo not in repo_names)
        ):
            continue
        activity = [r["last_write"] for r in group if r["last_write"] is not None]
        if (commit := first["last_commit_ms"]) is not None and commit <= scope.end_ms:
            activity.append(commit)
        last = max(activity, default=first["first_seen_ms"])
        age = (scope.end_ms - last) / _HOUR
        if age > cutoff:
            zombies.append(
                (
                    last,
                    {
                        "repoName": repo_names.get(repo, repo),
                        "branch": first["branch"] or "",
                        "lastActivityMs": last,
                        "ageHours": age,
                        "threadId": owners[0].thread_id if owners else None,
                    },
                )
            )
    return [row for _, row in sorted(zombies, key=lambda item: item[0])]


def load(
    db: sqlite3.Connection, scope: Scope, overlay: Path, zombie_hours: int
) -> dict[str, object]:
    sessions = load_sessions(db, scope, overlay)
    selected = {tid: s for tid, s in sessions.items() if s.active and scope.matches(s)}
    repo_names = {
        s.repo: s.label()["projectName"] or s.repo
        for s in sessions.values()
        if s.repo and scope.matches(s)
    }
    worktree_threads = [s for s in selected.values() if s.worktree]
    bursts, writers = _activity(db, scope, selected)
    lanes: set[str] = set()
    shown = []
    for burst in sorted(bursts, key=lambda b: b.end, reverse=True):
        if burst.thread not in lanes and len(lanes) == 24:
            continue
        lanes.add(burst.thread)
        shown.append(burst)
        if len(shown) == 400:
            break
    overlaps = _overlaps(bursts, repo_names)
    return {
        "window": scope.wire(),
        "coverage": {
            "worktreeThreads": len(worktree_threads),
            "repos": len(
                {s.repo for s in worktree_threads if s.repo}
                | {b.repo for b in bursts if b.repo}
            ),
        },
        "zombies": _zombies(db, scope, sessions, repo_names, zombie_hours),
        "readOnly": [
            {
                "threadId": s.thread_id,
                "title": s.label()["title"],
                "repoName": repo_names.get(s.repo, s.label()["projectName"]),
                "branch": s.branch,
                "startedAtMs": s.started,
            }
            for s in worktree_threads
            if s.thread_id not in writers
        ],
        "bursts": [
            {
                "lane": b.thread,
                "threadId": b.thread,
                "startMs": b.start,
                "endMs": b.end,
                "writes": b.writes,
                "overlap": b.overlap,
                "sameFile": b.same_file,
                "worktree": selected[b.thread].worktree,
            }
            for b in reversed(shown)
        ],
        "overlaps": overlaps,
        "capped": len(shown) < len(bursts),
    }
