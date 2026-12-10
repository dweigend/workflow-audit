"""Reference queries for context, file edits and worktrees."""

import json
import sqlite3
from collections import Counter

from .db import Scope
from .insights_db import (
    WRITES,
    Row,
    Session,
    ToolHistory,
    coalesce,
    dashboard_matches,
    has_table,
    optional,
    repeat_fields,
    rows,
    thread_label,
    tool_history,
)
from .stats import wilson

THRESHOLD = 150_000
CLOCK_KINDS = "('llm','compaction')"
RESULT_KINDS = "('tool','tool_substep','system')"
CACHE_TOKENS = "coalesce(s.cache_read_tokens,0)+coalesce(s.cache_write_tokens,0)"
FRESH_TOKENS = f"coalesce(s.input_tokens,0)+{CACHE_TOKENS}"


def _context_tokens(is_t3: str = "c.is_t3", harness: str = "s.harness") -> str:
    return f"""coalesce(nullif(s.context_total_tokens,0),
        CASE WHEN NOT ({is_t3}) AND {harness}='claude_code' THEN {FRESH_TOKENS} END)"""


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


def _span_usage(
    db: sqlite3.Connection,
    scope: Scope,
    *,
    totals: bool = False,
) -> sqlite3.Cursor:
    span = optional(db, "spans", "s.")
    tokens = span("result_tokens_est")
    parent = optional(db, "spans", "p.")("result_tokens_est")
    in_window = "" if totals else "AND p.started_at_ms BETWEEN :start AND :end"
    measured_parent = f"""s.kind='tool_substep' AND EXISTS (
        SELECT 1 FROM spans p WHERE p.span_id=s.parent_span_id AND {parent}>0 {in_window})"""
    clock_extras = summaries = restriction = ""
    result_fields = f"s.tool_name,{tokens}"
    result_filter = f"{tokens}>0"
    if totals:
        # Keep spans without measured results for repeat detection and token totals.
        fields, repeatable = repeat_fields(db)
        fields = fields.replace(
            "s.tool_name", "IIF(s.kind='system',NULL,s.tool_name)", 1
        )
        result_fields = f"{fields},coalesce({tokens},0),{measured_parent}"
        result_filter += f" OR ({repeatable})"
        clock_extras = f",{_context_tokens()}"
        summaries = f""",count(*) FILTER (WHERE s.kind='tool'),count(*) FILTER (WHERE s.kind='compaction'),
            coalesce(sum(CASE WHEN s.kind='llm' THEN
              CASE WHEN coalesce({span("input_includes_cache")},
                  s.harness IN ('codex','antigravity') OR (c.is_t3 AND s.harness='claude_code'))=1
                THEN max(coalesce(s.input_tokens,0),{CACHE_TOKENS}) ELSE {FRESH_TOKENS} END
              + coalesce(s.output_tokens,0) END),0)"""
    else:
        result_filter += f" AND NOT ({measured_parent})"
        restriction = (
            f"AND (s.kind IN {CLOCK_KINDS} OR s.kind IN {RESULT_KINDS} AND {tokens}>0)"
        )
    query = db.execute(
        f"""SELECT c.thread_id,
          json_group_array(json_array(s.started_at_ms,s.span_id,s.kind='llm'{clock_extras}))
            FILTER (WHERE s.kind IN {CLOCK_KINDS}),
          json_group_array(json_array(s.started_at_ms+coalesce(s.duration_ms,0),s.span_id,{result_fields}))
            FILTER (WHERE s.kind IN {RESULT_KINDS} AND ({result_filter})){summaries}
        FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
        WHERE s.started_at_ms BETWEEN :start AND :end {restriction} GROUP BY c.thread_id""",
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


REVIEW_NET_LOC = "sum(coalesce(f.lines_added,0)-coalesce(f.lines_deleted,0))"
MEASURED_EDIT = "(f.lines_added IS NOT NULL OR f.lines_deleted IS NOT NULL)"


def _edit_stats(db: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    query = f"""WITH edits AS (
        SELECT thread_id,rel_path,coalesce(lines_added,0) AS added,
               coalesce(lines_deleted,0) AS deleted,{MEASURED_EDIT} AS measured,
               dense_rank() OVER (PARTITION BY thread_id,rel_path ORDER BY at,span_id) AS edit_number
        FROM file_events f WHERE op IN {WRITES}
    ), per_thread AS (
        SELECT thread_id,count(DISTINCT rel_path) AS touchedFiles,
               sum(added+deleted) FILTER (WHERE measured) AS grossLoc,
               sum(added-deleted) FILTER (WHERE measured) AS netLoc,
               sum(IIF(edit_number>1,added+deleted,0)) FILTER (WHERE measured) AS reworkLoc
        FROM edits GROUP BY thread_id
    ) SELECT *,1.0*reworkLoc/nullif(grossLoc,0) AS reworkRatio FROM per_thread"""
    return {row["thread_id"]: row for row in db.execute(query)}


def _dashboard_stats(
    db: sqlite3.Connection,
    scope: Scope,
) -> tuple[dict[str, Row], dict[str, tuple[int, int, str]]]:
    query = _span_usage(db, scope, totals=True)
    files = tool_history(db)
    edits = _edit_stats(db)
    stats: dict[str, Row] = {}
    contexts: dict[str, tuple[int, int, str]] = {}
    for tid, clock_json, event_json, tool_calls, compactions, total in query:
        calls, timeline = [], []
        peak = final = 0
        final_key = (-1, "")
        for at, sid, llm, value in json.loads(clock_json):
            calls.append((at, sid, llm))
            if llm and value and value > 0:
                peak = max(peak, value)
                if (at, sid) > final_key:
                    final, final_key = value, (at, sid)
        if peak:
            contexts[tid] = peak, final, tid
        repeats = Counter()
        history = files.get(tid) or ToolHistory()
        for (
            at,
            sid,
            tool,
            args,
            error,
            result,
            exit_code,
            tokens,
            measured_parent,
        ) in json.loads(event_json):
            if tokens > 0 and not measured_parent:
                timeline.append((at, sid, tokens, None))
            if (
                tool
                and args
                and (
                    match := history.record(
                        (at, sid, tool, args, error, result, exit_code)
                    )
                )
            ):
                repeats[match[0]] += 1
        edits_for_thread = edits.get(tid)
        stats[tid] = dict(
            threadId=tid,
            toolCalls=tool_calls,
            compactions=compactions,
            totalTokens=total,
            errorRetries=repeats["identical_error_retry"],
            duplicateFetches=repeats["duplicate_fetch"],
            carryCostTokens=sum(item[-1] for item in _carry_values(calls, timeline)),
            touchedFiles=edits_for_thread["touchedFiles"] if edits_for_thread else 0,
            **{
                name: edits_for_thread[name] if edits_for_thread else None
                for name in ("grossLoc", "netLoc", "reworkLoc", "reworkRatio")
            },
        )
    return stats, contexts


def _context_rows(
    db: sqlite3.Connection, scope: Scope, targets: list[tuple[str, str, bool, str]]
) -> list[sqlite3.Row]:
    return list(
        db.execute(
            f"""SELECT j.value->>0 AS thread_id,s.span_id,s.kind,s.started_at_ms,
        {_context_tokens("j.value->>2<>0", "j.value->>3")} AS tokens
        FROM json_each(:targets) j CROSS JOIN spans s ON s.thread_id=j.value->>1
        WHERE s.started_at_ms BETWEEN :start AND :end AND s.kind IN {CLOCK_KINDS}
        ORDER BY s.thread_id,s.started_at_ms,s.span_id""",
            scope.params() | {"targets": json.dumps(targets)},
        )
    )


def _context_target(session: Session, source: str) -> tuple[str, str, bool, str]:
    return (
        session["threadId"],
        source,
        session["is_t3"] or source != session["threadId"],
        session["harness"],
    )


def _fallback_contexts(
    db: sqlite3.Connection,
    scope: Scope,
    selected: list[Session],
    contexts: dict[str, tuple[int, int, str]],
) -> None:
    sources = {
        s["threadId"]: t3["thread_id"]
        for s in selected
        if s["threadId"] not in contexts
        and not s["is_t3"]
        and (t3 := s["t3"]) is not None
    }
    targets = [
        _context_target(s, sources[tid])
        for s in selected
        if (tid := s["threadId"]) in sources
    ]
    for tid, _, kind, _, tokens in _context_rows(db, scope, targets):
        if kind == "llm" and tokens and tokens > 0:
            contexts[tid] = (
                max(contexts.get(tid, (0, 0, ""))[0], tokens),
                tokens,
                sources[tid],
            )


def context_series(session: Session, source: str, spans: list[sqlite3.Row]) -> Row:
    points, compact, crossings = [], [], []
    call, above = 0, False
    for _, span, kind, at, tokens in spans:
        if kind == "compaction":
            compact.append(at)
        else:
            call += 1
            if tokens and tokens > 0:
                if tokens > THRESHOLD and not above:
                    crossings.append(at)
                above = tokens > THRESHOLD
                points.append(
                    {
                        "call": call,
                        "spanId": span,
                        "atMs": at,
                        "contextTotalTokens": tokens,
                    }
                )
    is_t3 = session["is_t3"] or source != session["threadId"]
    return dict(
        **thread_label(session),
        sourceThreadId=source,
        callUnit="t3_turn" if is_t3 else "native_call",
        points=points,
        compactionTimestampsMs=compact,
        thresholdCrossingsMs=crossings,
    )


def dashboard_context(db: sqlite3.Connection, scope: Scope, session: Session) -> Row:
    source = session["threadId"]
    series = context_series(
        session, source, _context_rows(db, scope, [_context_target(session, source)])
    )
    if (
        not series["points"]
        and not session["is_t3"]
        and (t3 := session["t3"]) is not None
    ):
        source = t3["thread_id"]
        return context_series(
            session,
            source,
            _context_rows(db, scope, [_context_target(session, source)]),
        )
    return series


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
