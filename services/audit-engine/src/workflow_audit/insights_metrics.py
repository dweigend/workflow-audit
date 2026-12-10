"""Reference queries for carry and worktrees."""

import json
import sqlite3
from collections import Counter

from .db import Scope
from .insights_db import (
    WRITES,
    Row,
    Session,
    coalesce,
    dashboard_matches,
    has_table,
    optional,
    rows,
    thread_label,
)
from .stats import wilson

CLOCK_KINDS = "('llm','compaction')"
RESULT_KINDS = "('tool','tool_substep','system')"


def _carry_values[T](
    calls: list[tuple[int, str, bool]], results: list[tuple[int, str, int, T]]
):
    """Count forward from a result through the next compaction, breaking time ties by span ID."""
    later = position = 0
    calls.sort(reverse=True)
    for at, sid, tokens, detail in sorted(results, reverse=True):
        while position < len(calls) and calls[position][:2] > (at, sid):
            later = later + 1 if calls[position][2] else 0
            position += 1
        yield at, sid, tokens, detail, later, tokens * (later + 1)


def _span_usage(db: sqlite3.Connection, scope: Scope) -> sqlite3.Cursor:
    tokens = optional(db, "spans", "s.")("result_tokens_est")
    parent = optional(db, "spans", "p.")("result_tokens_est")
    measured_parent = f"""s.kind='tool_substep' AND EXISTS (
        SELECT 1 FROM spans p WHERE p.span_id=s.parent_span_id AND {parent}>0
          AND p.started_at_ms BETWEEN :start AND :end)"""
    query = db.execute(
        f"""SELECT c.thread_id,
          json_group_array(json_array(s.started_at_ms,s.span_id,s.kind='llm'))
            FILTER (WHERE s.kind IN {CLOCK_KINDS}),
          json_group_array(json_array(s.started_at_ms+coalesce(s.duration_ms,0),s.span_id,s.tool_name,{tokens}))
            FILTER (WHERE s.kind IN {RESULT_KINDS} AND {tokens}>0 AND NOT ({measured_parent}))
        FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
        WHERE s.started_at_ms BETWEEN :start AND :end
          AND (s.kind IN {CLOCK_KINDS} OR s.kind IN {RESULT_KINDS} AND {tokens}>0)
        GROUP BY c.thread_id""",
        scope.params(),
    )
    query.row_factory = None
    return query


def prepare_carry(db: sqlite3.Connection, scope: Scope) -> None:
    db.execute("""CREATE TEMP TABLE carried(thread_id,span_id,tool_name,at,
                   result_tokens_est,later_turns,cost)""")
    for tid, clock, results in _span_usage(db, scope):
        db.executemany(
            "INSERT INTO carried VALUES (?,?,?,?,?,?,?)",
            (
                (tid, sid, tool, at, tokens, later, cost)
                for at, sid, tokens, tool, later, cost in _carry_values(
                    [tuple(call) for call in json.loads(clock)],
                    [
                        (at, sid, tokens, tool)
                        for at, sid, tool, tokens in json.loads(results)
                    ],
                )
            ),
        )


def _prepare_worktree_cases(db: sqlite3.Connection) -> None:
    db.execute(
        f"""CREATE TEMP TABLE writers AS
           WITH mutations AS (
             SELECT DISTINCT thread_id,span_id,at,at+coalesce(duration_ms,0) AS ended_at
             FROM file_events WHERE op IN {WRITES}
           )
           SELECT m.thread_id,c.root_hash,c.project_key,
                  count(*) AS writes,min(m.at) AS first_at,max(m.ended_at) AS last_at
           FROM mutations m JOIN sessions c USING(thread_id) GROUP BY m.thread_id"""
    )
    db.execute("CREATE UNIQUE INDEX writers_id ON writers(thread_id)")
    db.execute("CREATE INDEX writers_root ON writers(root_hash, first_at)")
    db.execute("CREATE INDEX writers_project ON writers(project_key, first_at)")
    overlap = """peer.thread_id<>c.thread_id
        AND peer.first_at<=w.last_at AND peer.last_at>=w.first_at"""
    peer_id = " ORDER BY peer.first_at,peer.thread_id LIMIT 1"
    db.execute(
        f"""CREATE TEMP TABLE worktree_cases AS
           WITH candidates AS (
             SELECT c.thread_id,coalesce(w.writes,0) AS writes,
                    coalesce(
                      (SELECT peer.thread_id FROM writers peer WHERE peer.root_hash=c.root_hash
                       AND {overlap} {peer_id}),
                      (SELECT peer.thread_id FROM writers peer WHERE peer.project_key=c.project_key
                       AND {overlap} {peer_id})
                    ) AS concurrent_writer
             FROM sessions c LEFT JOIN writers w USING(thread_id)
             WHERE c.worktree OR c.strategy IN ('worktree','existing_worktree')
                OR c.trigger='git_worktree_add'
           )
           SELECT thread_id,writes, CASE WHEN writes=0 THEN 'read_only_worktree'
                          WHEN concurrent_writer IS NOT NULL THEN 'justified_concurrent_write'
                          ELSE 'single_writer_overhead' END AS classification
           FROM candidates"""
    )


LANE_FIELDS = """g.lane_id AS laneId,g.thread_id AS threadId,g.branch,
    g.base_sha AS baseSha,g.head_sha AS headSha,g.created_at_ms AS createdAtMs,
    g.merged_at_ms AS mergedAtMs,g.branch_deleted_at_ms AS branchDeletedAtMs,
    g.worktree_removed_at_ms AS worktreeRemovedAtMs,g.status,g.commit_count AS commitCount"""


def _worktree_lanes(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    if not has_table(db, "git_branch_lanes"):
        return []
    commit = optional(db, "git_commits", "c.")
    fallback = (
        "NULL"
        if commit("insertions") == "NULL"
        else f"""CASE WHEN g.commit_count=1 THEN (
        SELECT {commit("insertions")}-coalesce({commit("deletions")},0) FROM git_commits c
        WHERE c.repo_key=g.repo_key AND c.commit_sha=g.head_sha) END"""
    )
    return rows(
        db,
        f"""SELECT g.repo_key AS repoKey,{LANE_FIELDS},coalesce(g.net_loc,{fallback}) AS netLoc
        FROM git_branch_lanes g ORDER BY g.created_at_ms DESC,g.repo_key,g.lane_id""",
        scope,
    )


def _lanes(git: list[Row], worktrees: list[Row]) -> Row:
    counts = Counter(lane["classification"] for lane in worktrees)
    distinct = {
        lane["worktreeKey"]: lane["worktreeWrites"]
        for lane in worktrees
        if lane["worktreeKey"]
    }
    return {
        "gitLanes": git,
        "worktreeLanes": worktrees,
        "readOnlyRate": wilson(counts["read_only_worktree"], len(worktrees)),
        "concurrentWriteRate": wilson(
            counts["justified_concurrent_write"], len(worktrees)
        ),
        "readOnlyWorktreeRate": wilson(
            sum(writes == 0 for writes in distinct.values()), len(distinct)
        ),
    }


def _worktree_view(
    db: sqlite3.Connection,
    scope: Scope,
    selected: list[Session],
    aliases: dict[str, Session],
    labels: dict[str, Row],
    git: list[Row],
    all_time: bool,
) -> Row:
    _prepare_worktree_cases(db)
    cases = {
        row["thread_id"]: row
        for row in db.execute(
            "SELECT thread_id,writes,classification FROM worktree_cases"
        )
    }
    keys = {}
    counts: Counter[str] = Counter()
    for tid, case in cases.items():
        session = aliases[tid]
        if branch := session["branch"]:
            key = json.dumps(
                [coalesce(session["root"], session["project"]), branch],
                separators=(",", ":"),
                ensure_ascii=False,
            )
            keys[tid] = key
            counts[key] += case["writes"]
    lanes = []
    for s in selected:
        tid, t3 = s["threadId"], s["t3"]
        if t3 is None or tid not in cases:
            continue
        key, case = keys.get(tid), cases[tid]
        lanes.append(
            dict(
                **thread_label(s),
                branch=s["branch"],
                worktreeStrategy=t3["worktree_strategy"],
                worktreeTrigger=t3["worktree_trigger"],
                startedAtMs=t3["started_at_ms"],
                endedAtMs=t3["ended_at_ms"],
                lastActivityMs=s["updated"],
                writes=case["writes"],
                worktreeKey=key,
                worktreeWrites=counts[key] if key else None,
                classification=case["classification"],
            )
        )
    visible = []
    for lane in git:
        tid = str(lane["threadId"])
        session = aliases.get(tid)
        name = coalesce(
            session["projectName"] if session else None,
            labels.get(tid, {}).get("projectName"),
        )
        in_scope = (
            all_time
            or lane["status"] == "still_open"
            or any(
                isinstance(at, int) and scope.start_ms <= at <= scope.end_ms
                for at in (
                    lane["createdAtMs"],
                    lane["mergedAtMs"],
                    lane["branchDeletedAtMs"],
                    lane["worktreeRemovedAtMs"],
                    session["updated"] if session else None,
                )
            )
        )
        if in_scope and (
            (session and dashboard_matches(session, scope))
            or (
                not scope.harness
                and not scope.model
                and (not scope.project or scope.project in (lane["repoKey"], name))
            )
        ):
            visible.append(
                {
                    **lane,
                    "threadId": session["threadId"] if session else lane["threadId"],
                    "projectName": name,
                }
            )
    return _lanes(visible, lanes)
