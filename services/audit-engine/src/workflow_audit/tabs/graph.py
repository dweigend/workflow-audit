import sqlite3
from collections import defaultdict, deque
from itertools import islice
from json import dumps
from pathlib import Path

from ..db import TOKENS, Scope, Session, load_sessions


def links(db: sqlite3.Connection, end_ms: int):
    return db.execute(
        """WITH edges AS (
             SELECT parent_thread_id AS parent,child_thread_id AS child,role,
                    started_at_ms AS at,0 AS priority FROM delegations
             UNION ALL
             SELECT parent_thread_id,thread_id,NULL,started_at_ms,1
             FROM threads WHERE parent_thread_id IS NOT NULL
           )
           SELECT p.canonical_thread_id,c.canonical_thread_id,e.role
           FROM edges e JOIN threads p ON p.thread_id=e.parent
           JOIN threads c ON c.thread_id=e.child
           WHERE coalesce(e.at,c.started_at_ms)<=?
             AND p.canonical_thread_id<>c.canonical_thread_id
           ORDER BY e.priority,e.at DESC,e.parent,e.child,e.role""",
        (end_ms,),
    )


def forest(db: sqlite3.Connection, end_ms: int, sessions: dict[str, Session]):
    parents: dict[str, str] = {}
    roles: dict[str, str] = {}
    children: dict[str, list[str]] = defaultdict(list)
    for parent, child, role in links(db, end_ms):
        if parent not in sessions or child not in sessions or child in parents:
            continue
        ancestor = parent
        while ancestor != child and ancestor in parents:
            ancestor = parents[ancestor]
        if ancestor == child:
            continue
        parents[child] = parent
        roles[child] = role or ""
        children[parent].append(child)
    return parents, children, roles


def walk(root: str, children: dict[str, list[str]]):
    pending = deque([(root, 0)])
    while pending:
        thread, depth = pending.popleft()
        yield thread, depth
        pending.extend((child, depth + 1) for child in children.get(thread, ()))


def load(
    db: sqlite3.Connection, scope: Scope, overlay: Path, root: str | None
) -> dict[str, object]:
    sessions = load_sessions(db, scope, overlay)
    parents, children, roles = forest(db, scope.end_ms, sessions)
    active = {tid for tid, s in sessions.items() if s.active and scope.matches(s)}
    roots = []
    delegations = 0
    for tid in children.keys() - parents.keys():
        members = list(walk(tid, children))
        if active.isdisjoint(thread for thread, _ in members):
            continue
        delegations += len(members) - 1
        roots.append(
            (len(members) - 1, sessions[tid].started, tid, max(d for _, d in members))
        )
    roots.sort(key=lambda r: (-r[0], -r[1], r[2]))
    chosen = root or (roots[0][2] if roots else None)
    if root and (
        alias := db.execute(
            "SELECT canonical_thread_id FROM threads WHERE thread_id=?", (root,)
        ).fetchone()
    ):
        chosen = alias[0]
    tree = None
    if chosen in {row[2] for row in roots}:
        tree = _tree(db, scope.end_ms, chosen, sessions, parents, children, roles)
    return {
        "window": scope.wire(),
        "coverage": {"roots": len(roots), "delegations": delegations},
        "roots": [
            dict(
                **sessions[tid].label(),
                descendants=count,
                depth=depth,
                startedAtMs=start,
            )
            for count, start, tid, depth in roots[:30]
        ],
        "tree": tree,
    }


def _tree(db, end_ms, root, sessions, parents, children, roles):
    members = [tid for tid, _ in islice(walk(root, children), 61)]
    counts = db.execute(
        f"""SELECT t.canonical_thread_id,sum({TOKENS}),
                   max(EXISTS (SELECT 1 FROM review_outcomes r WHERE r.thread_id=t.thread_id
                       AND coalesce(r.started_at_ms,t.started_at_ms)<=:end))
            FROM threads t LEFT JOIN spans s ON s.thread_id=t.thread_id AND s.started_at_ms<=:end
            WHERE t.canonical_thread_id IN (SELECT value FROM json_each(:ids))
            GROUP BY t.canonical_thread_id""",
        {"ids": dumps(members[:60]), "end": end_ms},
    )
    usage = {tid: (tokens, bool(review)) for tid, tokens, review in counts}
    nodes = [
        {
            "id": tid,
            "parentId": parents.get(tid),
            "title": sessions[tid].label()["title"],
            "role": roles.get(tid, ""),
            "model": sessions[tid].model or "",
            "tokens": usage[tid][0],
            "review": usage[tid][1],
            "worktree": sessions[tid].worktree,
        }
        for tid in members[:60]
    ]
    return {"rootId": root, "truncated": len(members) > 60, "nodes": nodes}


def linked(db: sqlite3.Connection, end_ms: int, sessions: dict[str, Session], tid: str):
    peers: dict[str, dict[str, str | bool]] = defaultdict(
        lambda: {"parent": False, "child": False, "review": False}
    )
    relations = db.execute(
        """SELECT coalesce(p.canonical_thread_id,r.parent_thread_id),
                  coalesce(t.canonical_thread_id,r.thread_id) FROM review_outcomes r
           LEFT JOIN threads t ON t.thread_id=r.thread_id
           LEFT JOIN threads p ON p.thread_id=coalesce(r.parent_thread_id,t.parent_thread_id)"""
    )
    edges = [(p, c, "parent", "child") for p, c, _ in links(db, end_ms)]
    edges.extend((p, c, "review", "review") for p, c in relations)
    for parent, child, a, b in edges:
        other, flag = (
            (child, b) if parent == tid else (parent, a) if child == tid else (None, "")
        )
        if other and other != tid:
            title = sessions[other].label()["title"] if other in sessions else ""
            peers[other].update(threadId=other, title=title, **{flag: True})
    return list(peers.values())
