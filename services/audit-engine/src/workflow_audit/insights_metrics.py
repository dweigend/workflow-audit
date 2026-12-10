"""Dashboard projections for review, context, worktree and explorer views."""

import json
import re
import sqlite3
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from math import sqrt
from statistics import StatisticsError, correlation, quantiles
from typing import cast

from .insights_db import (
    PROVENANCE_NAMES,
    WRITES,
    Row,
    Scope,
    Session,
    ToolHistory,
    coalesce,
    dashboard_matches,
    has_table,
    optional,
    prepare_files,
    repeat_fields,
    rows,
    stored_labels,
    thread_label,
    tool_history,
)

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


def _review_totals(items: list[Row]) -> tuple[list[float], list[float], int, int]:
    changes = [
        cast(float, row["netLoc"]) for row in items if row.get("netLoc") is not None
    ]
    scores = [cast(float, row["score"]) for row in items if row["score"] is not None]
    verdicts = Counter(row["verdict"] for row in items)
    return changes, scores, verdicts["clean"], verdicts["clean"] + verdicts["blocker"]


THRESHOLD = 150_000
MEASURES = (
    "carryCostTokens",
    "peakContextTokens",
    "grossLoc",
    "netLoc",
    "reworkLoc",
    "reworkRatio",
    "touchedFiles",
    "toolCalls",
    "errorRetries",
    "duplicateFetches",
    "compactions",
    "reviewRounds",
    "durationMs",
)
FUNNEL_BASIS = (
    "Observed counts threads with a repeated error, duplicate fetch, or measured rework. Expected sums "
    "same-cohort rates stratified by role and changed-file count (0, 1–3, 4–10, 11+). Strata below 10 threads use the "
    "cohort rate. Control limits are Poisson-style 1 ± z/√E around O/E = 1, plotted against E."
)


def wilson(k: int, n: int) -> Row:
    result: Row = {"k": k, "n": n, "rate": None, "ciLow": None, "ciHigh": None}
    if n:
        z = 1.959963984540054
        rate = k / n
        denominator = 1 + z**2 / n
        center = (rate + z**2 / (2 * n)) / denominator
        half = z * sqrt((rate * (1 - rate) + z**2 / (4 * n)) / n) / denominator
        result.update(
            rate=rate, ciLow=max(0, center - half), ciHigh=min(1, center + half)
        )
    return result


def boxplot(values: list[float]) -> Row:
    values.sort()
    n = len(values)
    keys = ("min", "q1", "median", "ciLow", "ciHigh", "q3", "max", "mean")
    if n < 2 or values[0] == values[-1]:
        return {"n": n, **dict.fromkeys(keys, values[0] if n else None)}
    distribution = _bootstrap_medians(values)
    q1, med, q3 = quantiles(values, method="inclusive")
    limits = quantiles(distribution, n=40, method="inclusive")
    return {
        "n": n,
        "min": values[0],
        "q1": q1,
        "median": med,
        "ciLow": limits[0],
        "ciHigh": limits[-1],
        "q3": q3,
        "max": values[-1],
        "mean": sum(values) / n,
    }


def _bootstrap_medians(values: list[float]) -> list[float]:
    return [(values[lo] + values[hi]) / 2 for lo, hi in _median_resamples(len(values))]


@lru_cache(maxsize=64)
def _median_resamples(n: int) -> list[tuple[int, int]]:
    # Every boxplot with this size uses the same deterministic resamples.
    state = 42
    sample = [0] * n
    medians = []
    for _ in range(500):
        for i in range(n):
            state = (1664525 * state + 1013904223) & 0xFFFFFFFF
            sample[i] = (state * n) >> 32
        sample.sort()
        medians.append((sample[(n - 1) // 2], sample[n // 2]))
    return medians


def _ranks(values: tuple[float, ...]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    for _, ties in groupby(order, key=values.__getitem__):
        indexes = list(ties)
        stop = start + len(indexes)
        for index in indexes:
            ranks[index] = (start + stop - 1) / 2
        start = stop
    return ranks


def _correlations(records: list[Row]) -> list[list[Row]]:
    columns = [
        tuple(cast(float | None, row[key]) for row in records) for key in MEASURES
    ]
    matrix: list[list[Row]] = [[{} for _ in MEASURES] for _ in MEASURES]
    cache = lru_cache(maxsize=256)(_ranks)
    for i, xs in enumerate(columns):
        for j in range(i, len(columns)):
            pairs = [
                (x, y)
                for x, y in zip(xs, columns[j])
                if x is not None and y is not None
            ]
            rho = None
            if len(pairs) > 1:
                x, y = zip(*pairs)
                try:
                    rho = correlation(cache(x), cache(y))
                except StatisticsError:
                    pass
            matrix[i][j] = matrix[j][i] = {"n": len(pairs), "rho": rho}
    return matrix


def _number(row: Row, key: str) -> float:
    return cast(float | None, row[key]) or 0


def _friction(row: Row) -> float:
    return (
        _number(row, "errorRetries")
        + _number(row, "duplicateFetches")
        + (_number(row, "reworkLoc") > 0)
    )


def _stratum(row: Row) -> tuple[object, int]:
    files = _number(row, "touchedFiles")
    return row["role"], bisect_left((0, 3, 10), files)


def _explorer(records: list[Row], skills: dict[str, list[str]]) -> Row:
    eligible = [
        r
        for r in records
        if r["toolCalls"] or r["grossLoc"] is not None or _friction(r)
    ]
    totals, positives = (
        Counter(map(_stratum, eligible)),
        Counter(map(_stratum, (r for r in eligible if _friction(r)))),
    )
    baseline = positives.total() / len(eligible) if eligible else None
    rates = {
        key: positives[key] / n if n >= 10 else cast(float, baseline)
        for key, n in totals.items()
    }
    funnels = []
    for by, column in (("model", "model"), ("project", "projectName"), ("skill", None)):
        groups = defaultdict(list)
        for row in eligible:
            names = [row[column]] if column else skills.get(str(row["threadId"]), [])
            for name in names:
                if name:
                    groups[name].append(row)
        points = []
        for label, members in sorted(
            groups.items(), key=lambda item: (-len(item[1]), str(item[0]).casefold())
        ):
            n = len(members)
            observed = sum(bool(_friction(row)) for row in members)
            expected = sum(rates[_stratum(row)] for row in members)
            points.append(
                {
                    "label": label,
                    "n": n,
                    "observed": observed,
                    "expected": expected,
                    "observedRate": observed / n,
                    "expectedRate": expected / n,
                    "observedExpectedRatio": observed / expected if expected else None,
                }
            )
        funnels.append({"by": by, "points": points, "expectedRate": baseline})
    sample = records[:2500]
    return {
        "records": sample,
        "cohortThreads": len(records),
        "metrics": MEASURES,
        "spearman": _correlations(sample),
        "funnels": funnels,
        "funnelBasis": FUNNEL_BASIS,
    }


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


def _pareto(points: list[Row]) -> list[Row]:
    best, cost = float("inf"), -1.0
    points.sort(
        key=lambda p: (_number(p, "carryCostTokens"), _number(p, "frictionScore"))
    )
    for point in points:
        current, score = (
            _number(point, "carryCostTokens"),
            _number(point, "frictionScore"),
        )
        point["frontier"] = current > 0 and (
            score < best or (score == best and current == cost)
        )
        if current > 0 and score < best:
            best, cost = score, current
    return points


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


ROUND_MARKER = re.compile(r"\bR([1-9]\d*)\b", re.IGNORECASE | re.ASCII)
REVIEW_NOISE = frozenset(
    [
        "review",
        "reviews",
        "re",
        "rereview",
        "council",
        "check",
        "recheck",
        "prüft",
        "prüfen",
        "prüfung",
        "audit",
        "gate",
        "abnahme",
        "verify",
        "verification",
        "independent",
        "blind",
        "final",
        "second",
        "zweites",
        "zweiter",
        "nochmal",
        "erneut",
        "again",
        "of",
        "the",
        "and",
        "und",
        "der",
        "die",
        "das",
        "des",
        "den",
        "für",
        "for",
        "on",
        "von",
        "mit",
        "with",
        "nur",
        "lesen",
        "read",
        "only",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ]
)


@dataclass
class ReviewPackage:
    words: set[str]
    last_end: int
    start: int = -(10**20)
    round: int = 0
    closed: bool = False


def _sequence_rounds(reviews: list[Row]) -> None:
    packages: list[ReviewPackage] = []
    gap, parallel = 12 * 3_600_000, 10 * 60_000
    for review in sorted(
        reviews, key=lambda row: cast(int, coalesce(row["start"], row["end"], 0))
    ):
        at = cast(int, coalesce(review["start"], review["end"], 0))
        title = str(review["title"] or "")
        marker = ROUND_MARKER.search(title)
        cleaned = ROUND_MARKER.sub(" ", re.sub(r"\([^)]*\)", " ", title))
        words = set(re.findall(r"[^\W_]+", cleaned.lower())) - REVIEW_NOISE
        scores = (
            (len(words & p.words) / len(words | p.words) if words | p.words else 0, p)
            for p in packages
            if at - p.last_end <= gap
        )
        score, package = max(scores, key=lambda pair: pair[0], default=(0, None))
        if (
            package is None
            or score < 0.5
            or (package.closed and at - package.start > parallel)
        ):
            package = ReviewPackage(words, at)
            packages.append(package)
        if at - package.start > parallel:
            package.round += 1
            package.start = at
        package.words.update(words)
        package.last_end = max(package.last_end, cast(int, coalesce(review["end"], at)))
        package.closed |= review["verdict"] == "clean"
        review["round"] = int(marker[1]) if marker else package.round
        package.round = max(package.round, cast(int, review["round"]))


def _review_view(observations: list[Row]) -> Row:
    by_model: dict[str, list[Row]] = defaultdict(list)
    by_round: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for row in observations:
        model = str(row["reviewerModel"])
        by_model[model].append(row)
        name = ("R1", "R2", "R3", "R4+")[
            min(max(cast(int, row["round"] or 1) - 1, 0), 3)
        ]
        by_round[model, name].append(row)
    reviewers = []
    for model, items in by_model.items():
        values = [
            cast(float, row["netLoc"]) for row in items if row["netLoc"] is not None
        ]
        n = len(values)
        samples = sorted(
            items, key=lambda row: (row["netLoc"] is None, -_number(row, "end"))
        )
        reviewers.append(
            {
                "reviewerModel": model,
                "netLoc": boxplot(values),
                "evidenceLevel": "E1",
                "pctGrew": wilson(sum(value > 0 for value in values), n),
                "pctShrank": wilson(sum(value < 0 for value in values), n),
                "pctUnchanged": wilson(values.count(0), n),
                "sampleThreadIds": [row["threadId"] for row in samples[:5]],
            }
        )
    reviewers.sort(
        key=lambda row: (
            -_number(cast(Row, row["netLoc"]), "n"),
            str(row["reviewerModel"]).casefold(),
        )
    )
    rounds = []
    for (model, name), items in sorted(
        by_round.items(), key=lambda item: (item[0][0].casefold(), item[0][1])
    ):
        _, scores, clean, decided = _review_totals(items)
        scores = [score for score in scores if 0 <= score <= 10]
        rounds.append(
            {
                "reviewerModel": model,
                "round": name,
                "score": boxplot(scores),
                "evidenceLevel": "E1",
                "cleanRate": wilson(clean, decided),
                "otherReviews": len(items) - decided,
            }
        )
    return {"reviewers": reviewers, "rounds": rounds}


def _dashboard_reviews(
    db: sqlite3.Connection, scope: Scope, aliases: dict[str, Session]
) -> list[Row]:
    reviews = rows(
        db,
        """SELECT r.thread_id AS threadId,r.parent_thread_id AS parentId,
          base_model(nullif(r.reviewer_model,'')) AS model,r.verdict,r.score_10 AS score,
          r.started_at_ms AS start,r.completed_at_ms AS end,t.title
          FROM review_outcomes r LEFT JOIN threads t ON t.thread_id=r.thread_id
          WHERE coalesce(r.started_at_ms,r.completed_at_ms,0)<=:end ORDER BY r.started_at_ms,r.thread_id""",
        scope,
    )
    groups: dict[str, list[Row]] = defaultdict(list)
    for review in reviews:
        parent = str(review["parentId"] or "")
        review["parent"] = aliases[parent]["threadId"] if parent in aliases else parent
        groups[str(review["parent"] or review["threadId"])].append(review)
    for bucket in groups.values():
        _sequence_rounds(bucket)
    return reviews


def _observations(
    db: sqlite3.Connection,
    scope: Scope,
    reviews: list[Row],
    aliases: dict[str, Session],
    labels: dict[str, Row],
) -> list[Row]:
    starts: dict[object, list[float]] = defaultdict(list)
    implementers: dict[str, set[str]] = defaultdict(set)
    for review in reviews:
        if review["start"] is not None:
            starts[review["parent"] or review["threadId"]].append(
                _number(review, "start")
            )
    for s in aliases.values():
        if s["role"] == "implementation":
            parent = s["parent"] or ""
            implementers[
                aliases[parent]["threadId"] if parent in aliases else parent
            ].add(s["threadId"])
    observations, intervals = [], []
    for review in reviews:
        tid, parent_id = str(review["threadId"]), str(review["parent"])
        session, parent = aliases.get(tid), aliases.get(parent_id)
        at = cast(int | None, coalesce(review["end"], review["start"]))
        model = coalesce(
            session["model"] if session else None, review["model"], "Unknown model"
        )
        meta: Row = thread_label(session) if session else labels.get(tid, {})
        project = coalesce(
            session["project"] if session else None,
            parent["project"] if parent else None,
        )
        name = coalesce(
            meta.get("projectName"), parent["projectName"] if parent else None
        )
        if (
            at is None
            or not scope.start_ms <= at <= scope.end_ms
            or (scope.model and model != scope.model)
            or (scope.harness and meta.get("harness") != scope.harness)
            or (scope.project and scope.project not in (project, name))
        ):
            continue
        following = next(
            (value for value in starts[parent_id or tid] if value > at),
            scope.end_ms + 1,
        )
        if review["end"] is not None:
            writers = sorted(implementers[parent_id])
            if parent and parent["role"] != "review":
                writers.append(parent_id)
            intervals.extend(
                (len(observations), writer, at, following) for writer in writers
            )
        observations.append({**review, "reviewerModel": model, "netLoc": None})
    for index, net in db.execute(
        f"""SELECT j.value->>0,{REVIEW_NET_LOC}
          FROM json_each(?) j CROSS JOIN file_events f ON f.thread_id=j.value->>1
          WHERE f.at>j.value->>2 AND f.at<j.value->>3 AND f.op IN {WRITES}
            AND {MEASURED_EDIT} GROUP BY 1""",
        (json.dumps(intervals),),
    ):
        observations[index]["netLoc"] = net
    return observations


def _skill_names(
    db: sqlite3.Connection, selected: list[Session]
) -> dict[str, list[str]]:
    if not has_table(db, "thread_provenance"):
        return {}
    loaded = optional(db, "thread_provenance", "p.")("skills_loaded_json")
    names = ", ".join(f"j.value->>'{name}'" for name in PROVENANCE_NAMES)
    members = [(s["threadId"], member) for s in selected for member in s["members"]]
    result: dict[str, list[str]] = defaultdict(list)
    for tid, label in db.execute(
        f"""SELECT DISTINCT ids.value->>0,
          CASE j.type WHEN 'text' THEN j.value WHEN 'object' THEN coalesce({names}) END
          FROM json_each(?) ids CROSS JOIN thread_provenance p ON p.thread_id=ids.value->>1
          CROSS JOIN json_each(CASE WHEN json_valid({loaded}) THEN {loaded} END) j""",
        (json.dumps(members),),
    ):
        if label and (
            name := str(label).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        ):
            result[tid].append(name)
    return result


def _dashboard_pareto(
    db: sqlite3.Connection,
    scope: Scope,
    selected: list[Session],
    stats: dict[str, Row],
    contexts: dict[str, tuple[int, int, str]],
) -> Row:
    measured = [s for s in selected if s["threadId"] in contexts]
    by_role: dict[tuple[str, str], list[tuple[int, int, str]]] = defaultdict(list)
    for s in measured:
        by_role[s["harness"], s["role"]].append(contexts[s["threadId"]])
    groups = [
        {
            "harness": h,
            "role": r,
            "peak": boxplot([v[0] for v in group]),
            "final": boxplot([v[1] for v in group]),
            "overThreshold": wilson(sum(v[0] > THRESHOLD for v in group), len(group)),
            "evidenceLevel": "E1",
        }
        for (h, r), group in by_role.items()
    ]
    featured = list(
        {
            s["threadId"]: s
            for s in (
                [s for s in measured if s["orchestrator"]][:8]
                + sorted(measured, key=lambda s: -contexts[s["threadId"]][0])[:12]
            )
        }.values()
    )
    targets = [_context_target(s, contexts[s["threadId"]][2]) for s in featured]
    spans = {
        tid: list(group)
        for tid, group in groupby(
            _context_rows(db, scope, targets), key=lambda row: row[0]
        )
    }
    sawtooth = [
        context_series(s, contexts[s["threadId"]][2], spans.get(s["threadId"], []))
        for s in featured
    ]
    points = []
    for s in selected:
        metrics = stats[s["threadId"]]
        total = _number(metrics, "totalTokens")
        points.append(
            dict(
                **thread_label(s),
                carryCostTokens=metrics["carryCostTokens"],
                totalTokens=total,
                reworkRatio=metrics["reworkRatio"],
                frictionScore=_friction(metrics),
                netLocPer100k=_number(metrics, "netLoc") * 100_000 / total
                if total > 0 and metrics["netLoc"] is not None
                else None,
            )
        )
    return {
        "thresholdTokens": THRESHOLD,
        "groups": groups,
        "sawtooth": sawtooth,
        "pareto": _pareto(points),
    }


def dashboard_insights(
    db: sqlite3.Connection,
    scope: Scope,
    sessions: list[Session],
    aliases: dict[str, Session],
    *,
    all_time: bool,
) -> Row:
    prepare_files(db, scope, all_writers=True)
    reviews, git = (
        _dashboard_reviews(db, scope, aliases),
        _worktree_lanes(db, scope),
    )
    ids = {
        str(row["threadId"])
        for row in [*reviews, *git]
        if row["threadId"] and row["threadId"] not in aliases
    }
    labels = stored_labels(db, ids)
    selected = [s for s in sessions if dashboard_matches(s, scope)]
    stats, contexts = _dashboard_stats(db, scope)
    _fallback_contexts(db, scope, selected, contexts)
    lanes = _worktree_view(db, scope, selected, aliases, labels, git, all_time)
    classes = {
        row["threadId"]: row["classification"]
        for row in cast(list[Row], lanes["worktreeLanes"])
    }
    rounds = defaultdict(set)
    for review in reviews:
        if (
            scope.start_ms
            <= cast(int, coalesce(review["end"], review["start"], 0))
            <= scope.end_ms
        ):
            rounds[review["parent"]].add(review["round"])
    records = []
    for s in selected:
        tid = s["threadId"]
        row = {key: value for key, value in stats[tid].items() if key != "totalTokens"}
        row.update(
            peakContextTokens=contexts.get(tid, (None,))[0],
            reviewRounds=len(rounds[tid]),
            durationMs=max(
                0,
                min(scope.end_ms, cast(int, coalesce(s["ended"], s["updated"])))
                - max(scope.start_ms, s["started"]),
            ),
            harness=s["harness"],
            model=s["model"],
            projectName=s["projectName"],
            worktreeClass=classes.get(tid),
            role=s["role"],
        )
        records.append(row)
    observations = _observations(db, scope, reviews, aliases, labels)
    explorer = _explorer(records, _skill_names(db, selected))
    return {
        "v1ReviewImpact": _review_view(observations),
        "v2ContextPareto": _dashboard_pareto(db, scope, selected, stats, contexts),
        "v3WorktreeLanes": lanes,
        "v4Explorer": explorer,
    }


def dashboard_fixture(fixture: Row) -> Row:
    context = cast(Row, fixture["v2ContextPareto"])
    lanes = _lanes(
        cast(list[Row], fixture["gitLanes"]),
        cast(list[Row], fixture["worktreeLanes"]),
    )
    explorer = _explorer(
        cast(list[Row], fixture["records"]),
        cast(dict[str, list[str]], fixture["skills"]),
    )
    return {
        "v1ReviewImpact": _review_view(cast(list[Row], fixture["reviews"])),
        "v2ContextPareto": {
            **context,
            "pareto": _pareto(cast(list[Row], context["pareto"])),
        },
        "v3WorktreeLanes": lanes,
        "v4Explorer": explorer,
    }
