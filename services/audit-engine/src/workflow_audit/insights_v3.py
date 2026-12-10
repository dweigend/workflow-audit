"""Design Lock v3 projections over the dashboard's read-only snapshot."""

import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations, groupby
from pathlib import Path, PurePosixPath
from random import Random
from statistics import fmean, median, quantiles
from typing import cast

from .insights_db import (
    FETCH_NAMES,
    LEGACY_ERRORS,
    WRITES,
    Row,
    Scope,
    Session,
    optional,
    ratio,
    rows,
)
from .insights_metrics import ROUND_MARKER, wilson

DAY_MS = 86_400_000
BURST_GAP_MS = 300_000
CLOCK_LIFETIME_MS = 600_000
LOOKBACK_CALLS = 20
THRESHOLDS = (50_000, 75_000, 100_000, 125_000, 150_000, 175_000, 200_000, 250_000)
BAND_LIMITS = (0, 50_000, 100_000, 150_000, None)
BAND_LABELS = ("<50k", "50–100k", "100–150k", ">150k")
BAND_METRICS = (
    "failedRunsPer100",
    "repeatErrorsPer100",
    "duplicateFetchesPer100",
    "fixEchoPer100",
)
CLOCK_SOURCES = {
    "direct_context": "Positive context snapshots from one selected stream per session.",
    "native_input_accounting": "Native Claude input plus cache accounting for calls with exclusive input.",
}
EXCLUDED_CLASSES = (
    "lock",
    "generated",
    "assets",
    "test",
    "docs",
    "config",
    "external",
    "migration",
)
ARMS = ("max_2_rounds", "baseline")
CLEAN_VERDICTS = {"clean", "blocker"}


def _ci(successes: int, total: int) -> Row:
    interval = wilson(successes, total)
    return {"low": interval["ciLow"], "high": interval["ciHigh"]}


def _latest(row: Row) -> int:
    return cast(int, row.get("end") or row.get("start") or 0)


def _review_rows(
    db: sqlite3.Connection, scope: Scope, aliases: dict[str, Session]
) -> list[Row]:
    col = optional(db, "review_outcomes", "r.")
    reviews = rows(
        db,
        f"""SELECT r.thread_id AS threadId,coalesce(r.parent_thread_id,t.parent_thread_id) AS parentId,
              r.verdict,coalesce(r.started_at_ms,t.started_at_ms) AS start,r.completed_at_ms AS end,
              r.round_index AS round,base_model(nullif(r.reviewer_model,'')) AS model,t.title,
              base_model(nullif(r.implementer_model,'')) AS implementer,
              {col("review_chain_id")} AS chainId,{col("round_source")} AS roundSource,
              coalesce({col("reviewer_key")},base_model(nullif(r.reviewer_model,'')),'unknown') AS reviewer,
              {col("new_blockers_r2_plus")} AS newBlockers,{col("chain_outcome")} AS outcome,
              t.harness,t.project_key AS project,{optional(db, "threads", "t.")("project_name")} AS projectName
            FROM review_outcomes r LEFT JOIN threads t USING(thread_id)""",
        scope,
    )
    future_chains = {
        row["chainId"]
        for row in reviews
        if _latest(row) > scope.end_ms and row["chainId"]
    }
    reviews = [
        row
        for row in reviews
        if cast(int, row["start"] or row["end"] or 0) <= scope.end_ms
    ]
    for row in reviews:
        if col("round_source") == "NULL" and ROUND_MARKER.search(
            str(row["title"] or "")
        ):
            row["roundSource"] = "marker"
        if row["chainId"] in future_chains:
            row["outcome"] = None
        session = aliases.get(cast(str, row["threadId"]))
        parent = aliases.get(cast(str, row["parentId"]))
        if session:
            row["threadId"] = session["threadId"]
        if parent:
            row["parentId"] = parent["threadId"]
            row["implementer"] = row["implementer"] or parent["model"]
        row["inWindow"] = (
            scope.start_ms <= _latest(row) <= scope.end_ms
            and (not scope.harness or scope.harness == row["harness"])
            and (
                not scope.model
                or scope.model == (session["model"] if session else None)
                or scope.model == row["model"]
            )
            and (
                not scope.project
                or scope.project in (row["project"], row["projectName"])
                or parent is not None
                and scope.project in (parent["project"], parent["projectName"])
            )
        )
        if row["end"] is not None and cast(int, row["end"]) > scope.end_ms:
            row["verdict"], row["newBlockers"], row["end"] = None, None, None
            row["inWindow"] = False
    return reviews


def _reviews(reviews: list[Row], as_of: int) -> tuple[Row, list[Row]]:
    visible = [row for row in reviews if row["inWindow"]]
    total = len(visible)
    decided = sum(row["verdict"] in CLEAN_VERDICTS for row in visible)
    markers = sum(row["roundSource"] == "marker" for row in visible)
    selected = {row["chainId"] for row in visible if row["chainId"]}
    grouped: dict[object, list[Row]] = defaultdict(list)
    for row in reviews:
        if row["chainId"] in selected:
            grouped[row["chainId"]].append(row)

    chains: list[Row] = []
    reached: Counter[int] = Counter()
    clean_by: Counter[int] = Counter()
    reviewers: dict[object, list[Row]] = defaultdict(list)
    for chain_id, group in grouped.items():
        group.sort(key=lambda row: (_latest(row), str(row["threadId"])))
        last = group[-1]
        clean_rounds = [
            cast(int, row["round"])
            for row in group
            if row["verdict"] == "clean" and row["round"]
        ]
        rounds = max((cast(int, row["round"] or 0) for row in group), default=0)
        clean = min(clean_rounds, default=None)
        latest = min(as_of, _latest(last))
        recorded = last["outcome"]
        if clean is not None or recorded == "clean":
            outcome = "clean"
        elif recorded == "closed_unclean" or (
            recorded is None and as_of - latest > DAY_MS // 2
        ):
            outcome = "closed_unclean"
        else:
            outcome = "open"
        sources = {row["roundSource"] for row in group if row["roundSource"]}
        round_source = "marker" if "marker" in sources else last["roundSource"]
        r2_plus = [row for row in group if cast(int, row["round"] or 0) >= 2]
        new_blockers = sum(cast(int, row["newBlockers"] or 0) for row in r2_plus)
        measured = sum(row["newBlockers"] is not None for row in r2_plus)
        reviewers[last["reviewer"]].append(
            {
                "r2": len(r2_plus),
                "measured": measured,
                "new": new_blockers,
                "threads": [
                    row["threadId"] for row in reversed(r2_plus) if row["newBlockers"]
                ],
            }
        )
        for boundary in range(1, 5):
            reached[boundary] += rounds >= boundary
            clean_by[boundary] += clean is not None and (
                boundary == 4 or clean <= boundary
            )
        chains.append(
            {
                "chainId": chain_id,
                "parentThreadId": last["parentId"],
                "reviewer": last["reviewer"],
                "rounds": rounds,
                "outcome": outcome,
                "roundSource": round_source,
                "hasScopeCreep": new_blockers > 0,
                "threadIds": list(dict.fromkeys(row["threadId"] for row in group)),
                "latestAtMs": latest,
                "implementer": last["implementer"],
            }
        )

    chains.sort(key=lambda row: (-cast(int, row["latestAtMs"]), str(row["chainId"])))
    counts = Counter(row["outcome"] for row in chains)
    n = len(chains)
    creep = []
    for reviewer, groups in reviewers.items():
        observed = sum(cast(int, g["new"]) for g in groups)
        creep.append(
            {
                "reviewer": reviewer,
                "chains": len(groups),
                "r2PlusReviews": sum(cast(int, g["r2"]) for g in groups),
                "newBlockersR2Plus": observed,
                "rate": ratio(observed, sum(cast(int, g["measured"]) for g in groups)),
                "sampleThreadIds": list(
                    dict.fromkeys(
                        tid for g in groups for tid in cast(list[str], g["threads"])
                    )
                )[:8],
            }
        )
    creep.sort(
        key=lambda row: (-cast(int, row["newBlockersR2Plus"]), str(row["reviewer"]))
    )
    return (
        {
            "coverage": {
                "totalReviews": total,
                "decidedReviews": decided,
                "unclearReviews": total - decided,
                "coverageRatio": ratio(decided, total),
                "markerReviews": markers,
                "markerShare": ratio(markers, total),
            },
            "staircase": [
                {
                    "round": r,
                    "label": f"R{r}" if r < 4 else "R4+",
                    "chainsReached": reached[r],
                    "cumulativeClean": clean_by[r],
                    "cumulativeCleanRate": ratio(clean_by[r], n),
                    "ci95": _ci(clean_by[r], n),
                }
                for r in range(1, 5)
            ],
            "outcomes": {
                "totalChains": n,
                "clean": counts["clean"],
                "closedUnclean": counts["closed_unclean"],
                "open": counts["open"],
            },
            "scopeCreep": creep,
            "chains": [
                {k: v for k, v in row.items() if k != "implementer"}
                for row in chains[:40]
            ],
        },
        chains,
    )


def _blocker_windows(
    reviews: list[Row], sessions: list[Session], aliases: dict[str, Session]
) -> dict[str, list[tuple[int, int]]]:
    parents: dict[str, list[Row]] = defaultdict(list)
    for row in reviews:
        if parent := cast(str | None, row["parentId"]):
            parents[parent].append(row)
    windows = {}
    for parent, group in parents.items():
        starts = sorted(
            cast(int, row["start"]) for row in group if row["start"] is not None
        )
        intervals = []
        for row in group:
            if row["verdict"] != "blocker" or row["end"] is None:
                continue
            at = cast(int, row["end"])
            following = bisect_right(starts, at)
            end = (
                min(starts[following], at + DAY_MS // 2)
                if following < len(starts)
                else at + DAY_MS // 2
            )
            intervals.append((at, end))
        if intervals:
            windows[parent] = sorted(set(intervals))
    for s in sessions:
        if s["role"] == "implementation" and (parent := s["parent"]):
            canonical = aliases[parent]["threadId"] if parent in aliases else parent
            if canonical in windows:
                windows[s["threadId"]] = windows[canonical]
    return windows


@dataclass(slots=True)
class Write:
    thread: str
    span: str
    path: str
    file_class: str
    at: int
    end: int
    added: int | None
    deleted: int | None
    depth: int = 0
    echo_from: int | None = None
    post_review: bool = False

    @property
    def measured(self) -> bool:
        return self.added is not None and self.deleted is not None

    @property
    def fixed(self) -> bool:
        return self.echo_from is not None or self.post_review


@lru_cache(maxsize=8192)
def _legacy_file_class(path: str, stored: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    if name.endswith(".lock") or name in {
        "package-lock.json",
        "npm-shrinkwrap.json",
        "pnpm-lock.yaml",
        "bun.lockb",
        "go.sum",
        "packages.lock.json",
    }:
        return "lock"
    if stored != "prod":
        return stored
    if name.endswith(
        (
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".svg",
            ".woff",
            ".woff2",
            ".ttf",
            ".ico",
            ".pdf",
            ".mp4",
            ".mp3",
        )
    ):
        return "assets"
    directories = set(path.lower().split("/")[:-1])
    if directories & {"migrations", "alembic"}:
        return "migration"
    if directories & {
        "i18n",
        "l10n",
        "locale",
        "locales",
        "translations",
    } or name.endswith((".po", ".pot", ".mo")):
        return "i18n"
    return stored


def _write_events(db: sqlite3.Connection, scope: Scope) -> list[Write]:
    return [
        Write(
            tid,
            span,
            path,
            "external"
            if path.startswith("$external/")
            else _legacy_file_class(path, cls),
            at,
            min(scope.end_ms, end),
            added,
            deleted,
        )
        for tid, span, path, cls, at, end, added, deleted in db.execute(
            f"""SELECT thread_id,span_id,rel_path,file_class,at,at+coalesce(duration_ms,0),
                     sum(lines_added),sum(lines_deleted)
                FROM file_events WHERE op IN {WRITES}
                GROUP BY thread_id,span_id,rel_path,file_class
                ORDER BY thread_id,at,span_id,rel_path"""
        )
    ]


def _failure_predicate(
    db: sqlite3.Connection, *, include_verification: bool = False
) -> str:
    col = optional(db, "spans", "s.")
    observed = f"{col('exit_code')}<>0 OR nullif(s.error_hash,'') IS NOT NULL"
    if include_verification:
        return f"({col('verify_kind')} IS NOT NULL OR {observed})"
    return f"({observed})"


def _write_history(
    db: sqlite3.Connection,
    scope: Scope,
    writes: list[Write],
    blockers: dict[str, list[tuple[int, int]]],
) -> None:
    if not writes:
        return
    targets = sorted({(w.thread, w.path) for w in writes})
    history = {
        (tid, path): (depth, last)
        for tid, path, depth, last in db.execute(
            f"""SELECT j.value->>0,j.value->>1,count(DISTINCT s.span_id),max(s.started_at_ms)
                FROM json_each(:targets) j CROSS JOIN span_file_ops f
                   ON f.thread_id=j.value->>0 AND f.rel_path=j.value->>1
                JOIN spans s ON s.span_id=f.span_id
                WHERE s.started_at_ms<:start AND s.kind<>'checkpoint' AND f.op IN {WRITES}
                GROUP BY j.key""",
            {"targets": json.dumps(targets), "start": scope.start_ms},
        )
    }
    starts = dict.fromkeys((tid for tid, _ in targets), scope.start_ms)
    for (tid, _), (_, last) in history.items():
        starts[tid] = min(starts[tid], last)
    failures: dict[str, list[int]] = defaultdict(list)
    for tid, at in db.execute(
        f"""SELECT j.value->>0,s.started_at_ms+coalesce(s.duration_ms,0)
             FROM json_each(:starts) j CROSS JOIN spans s
               ON s.thread_id=j.value->>0 AND s.started_at_ms BETWEEN j.value->>1 AND :end
             WHERE s.kind IN ('tool','tool_substep','verification','verify_gate','full_verification')
               AND {_failure_predicate(db, include_verification=True)}
               AND s.started_at_ms+coalesce(s.duration_ms,0)<=:end
             ORDER BY 1,2""",
        {"starts": json.dumps(list(starts.items())), "end": scope.end_ms},
    ):
        failures[tid].append(at)
    for w in writes:
        key = (w.thread, w.path)
        depth, previous = history.get(key, (0, None))
        w.depth = depth + 1
        history[key] = w.depth, w.at
        events = failures[w.thread]
        index = bisect_right(events, previous) if previous is not None else len(events)
        if index < len(events) and events[index] < w.at:
            w.echo_from = previous
        times = blockers.get(w.thread, [])
        after = bisect_left(times, (w.at, 0))
        w.post_review = after > 0 and w.at < times[after - 1][1]


def _workspace_keys(
    db: sqlite3.Connection, aliases: dict[str, Session]
) -> dict[str, str]:
    repo = optional(db, "threads")("repo_key")
    if repo == "NULL":
        return {}
    return {
        session["threadId"]: key
        for tid, key in db.execute(
            "SELECT thread_id,repo_key FROM threads WHERE repo_key<>''"
        )
        if (session := aliases.get(tid)) is not None
    }


def _category(
    fixing: int,
    work: int,
    follow: float | None,
    depth: int,
    growth: int,
    concentrated: bool,
    days: int,
) -> str:
    if fixing >= 3 and days >= 2 and fixing / work >= 0.5 and (follow or 0) >= 0.3:
        return "fix_magnet"
    if work >= 3 and fixing / work < 0.25 and depth <= 2 and growth > 0:
        return "busy_feature"
    return "concentrated" if concentrated else "normal"


def _file_summary(groups: dict[str, list[Write]]) -> tuple[Row, set[str]]:
    eligible = concentrated_count = repeated = corroborated = 0
    concentrated_units = set()
    for tid, group in groups.items():
        measured = [w for w in group if w.measured]
        gross = sum(cast(int, w.added) + cast(int, w.deleted) for w in measured)
        if len(measured) * 5 < len(group) * 4 or gross < 20:
            continue
        eligible += 1
        paths = {w.path for w in group}
        repeat_share = (len(group) - len(paths)) / len(group)
        net = sum(cast(int, w.added) - cast(int, w.deleted) for w in measured)
        deep = [w for w in measured if w.depth >= 3]
        net_deep = sum(cast(int, w.added) - cast(int, w.deleted) for w in deep)
        if len(paths) <= 3 and repeat_share <= 0.25 and net >= 20:
            concentrated_count += 1
            concentrated_units.add(tid)
        if (
            len(group) >= 5
            and repeat_share >= 0.5
            and net_deep >= max(20, gross * 0.10)
        ):
            repeated += 1
            corroborated += (
                sum(
                    cast(int, w.added) - cast(int, w.deleted)
                    for w in deep
                    if w.echo_from is not None
                )
                > 0
            )
    return {
        "eligibleSessions": eligible,
        "concentratedGrowthCount": concentrated_count,
        "repeatedGrowthCount": repeated,
        "repeatedWithFixEchoCount": corroborated,
        "unmeasuredCount": len(groups) - eligible,
    }, concentrated_units


def _hotspot(
    repo: str, path: str, group: list[Write], concentrated: set[str], end_ms: int
) -> Row:
    units: dict[str, list[Write]] = defaultdict(list)
    for w in group:
        units[w.thread].append(w)
    fixing = {tid for tid, ws in units.items() if any(w.fixed for w in ws)}
    fixes = sorted((w.at, w.thread) for w in group if w.echo_from is not None)
    fix_times = [at for at, _ in fixes]
    followed = eligible = 0
    for tid, ws in units.items():
        end = max(w.at for w in ws)
        if end + 2 * DAY_MS > end_ms:
            continue
        eligible += 1
        first = bisect_right(fix_times, end)
        last = bisect_right(fix_times, end + 2 * DAY_MS)
        followed += any(fixes[i][1] != tid for i in range(first, last))
    observed = [w for w in group if w.measured]
    gross = sum(cast(int, w.added) + cast(int, w.deleted) for w in observed)
    net = sum(cast(int, w.added) - cast(int, w.deleted) for w in observed)
    deep_growth = sum(
        cast(int, w.added) - cast(int, w.deleted) for w in observed if w.depth >= 3
    )
    nonfix_growth = sum(
        cast(int, w.added) - cast(int, w.deleted) for w in observed if not w.fixed
    )
    depth = max(w.depth for w in group)
    follow_rate = ratio(followed, eligible)
    return {
        "relPath": path,
        "repoKey": repo,
        "workUnits": len(units),
        "fixingWorkUnits": len(fixing),
        "fixShare": ratio(len(fixing), len(units)),
        "fixEchoCount": len(fixes),
        "followUpFix48hRate": follow_rate,
        "maxDepth": depth,
        "grossLoc": gross if observed else None,
        "netLoc": net if observed else None,
        "thirdPlusGrowthLoc": max(0, deep_growth) if observed else None,
        "category": _category(
            len(fixing),
            len(units),
            follow_rate,
            depth,
            nonfix_growth,
            bool(concentrated.intersection(units)),
            len({w.at // DAY_MS for w in group if w.fixed}),
        ),
        "threadIds": sorted(
            units, key=lambda tid: (-max(w.at for w in units[tid]), tid)
        )[:20],
    }


def _coupling(groups: dict[str, list[Write]], repos: dict[str, str]) -> list[Row]:
    counts: Counter[tuple[str, str]] = Counter()
    pairs: Counter[tuple[str, str, str]] = Counter()
    fix_pairs: Counter[tuple[str, str, str]] = Counter()
    for tid, writes in groups.items():
        repo = repos.get(tid)
        paths = sorted({w.path for w in writes})
        if repo is None or not 2 <= len(paths) <= 50:
            continue
        echo = {w.path for w in writes if w.echo_from is not None}
        counts.update((repo, path) for path in paths)
        pairs.update((repo, a, b) for a, b in combinations(paths, 2))
        fix_pairs.update((repo, a, b) for a, b in combinations(sorted(echo), 2))
    result: list[Row] = []
    for (repo, a, b), shared in pairs.items():
        support_a, support_b = counts[repo, a], counts[repo, b]
        confidence = shared / min(support_a, support_b)
        if shared < 2 or confidence < 0.5:
            continue
        fixed = fix_pairs[repo, a, b]
        expected = PurePosixPath(a).parent == PurePosixPath(b).parent
        result.append(
            {
                "fileA": a,
                "fileB": b,
                "sharedUnits": shared,
                "confidence": confidence,
                "jaccard": shared / (support_a + support_b - shared),
                "duringFixShare": fixed / shared,
                "kind": "during_fix"
                if fixed >= 2
                else "expected"
                if expected
                else "hidden",
            }
        )
    result.sort(
        key=lambda row: (
            -cast(int, row["sharedUnits"]),
            -cast(float, row["jaccard"]),
            str(row["fileA"]),
            str(row["fileB"]),
        )
    )
    return result[:30]


def _files(writes: list[Write], repos: dict[str, str], end_ms: int) -> Row:
    units: dict[str, list[Write]] = defaultdict(list)
    paths: dict[tuple[str, str], list[Write]] = defaultdict(list)
    excluded = dict.fromkeys(EXCLUDED_CLASSES, 0)
    for w in writes:
        if w.file_class == "prod":
            units[w.thread].append(w)
            if repo := repos.get(w.thread):
                paths[repo, w.path].append(w)
        elif w.file_class in excluded:
            excluded[w.file_class] += 1
    summary, concentrated = _file_summary(units)
    summary["excludedWritesByClass"] = excluded
    hotspots = [
        _hotspot(repo, path, group, concentrated, end_ms)
        for (repo, path), group in paths.items()
    ]
    hotspots.sort(
        key=lambda row: (
            -cast(int, row["fixingWorkUnits"]),
            -cast(float, row["followUpFix48hRate"] or 0),
            -cast(int, row["workUnits"]),
            -cast(int, row["maxDepth"]),
            str(row["repoKey"]),
            str(row["relPath"]),
        )
    )
    return {
        "summary": summary,
        "hotspots": hotspots[:60],
        "coupling": _coupling(units, repos),
    }


@dataclass(slots=True)
class Burst:
    thread: str
    label: str
    repo: str
    key: str
    branch: str | None
    start: int
    end: int
    spans: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    overlap: bool = False
    collision: bool = False

    def wire(self) -> Row:
        return {
            "threadId": self.thread,
            "label": self.label,
            "worktreeKey": self.key,
            "branch": self.branch,
            "startMs": self.start,
            "endMs": self.end,
            "writes": len(self.spans),
            "files": sorted(self.paths),
            "concurrentOverlap": self.overlap,
            "sameFileCollision": self.collision,
        }


def _worktrees(
    writes: list[Write],
    places: dict[str, tuple[str, str, str | None, str]],
    lanes: Row,
    scope: Scope,
    selected: set[str],
) -> Row:
    bursts = []
    for tid, group in groupby(writes, key=lambda w: w.thread):
        place = places.get(tid)
        if place is None:
            continue
        repo, key, branch, title = place
        burst = None
        for w in group:
            if burst is None or w.at - burst.end >= BURST_GAP_MS:
                burst = Burst(tid, title, repo, key, branch, w.at, w.end)
                bursts.append(burst)
            burst.end = max(burst.end, w.end)
            burst.spans.add(w.span)
            burst.paths.add(w.path)

    bursts.sort(key=lambda b: (b.repo, b.start, b.thread))
    collisions: dict[tuple[str, str, int, int], set[str]] = defaultdict(set)
    for _, group in groupby(bursts, key=lambda b: b.repo):
        active: list[Burst] = []
        for burst in group:
            active = [peer for peer in active if peer.end >= burst.start]
            for peer in active:
                if peer.thread == burst.thread:
                    continue
                burst.overlap = peer.overlap = True
                if burst.key != peer.key or not (
                    {burst.thread, peer.thread} & selected
                ):
                    continue
                for path in peer.paths & burst.paths:
                    burst.collision = peer.collision = True
                    collisions[
                        path, burst.key, burst.start, min(burst.end, peer.end)
                    ].update((peer.thread, burst.thread))
            active.append(burst)

    lanes_by_thread = cast(list[Row], lanes["worktreeLanes"])
    read_only = [
        row["threadId"]
        for row in lanes_by_thread
        if row["classification"] == "read_only_worktree"
    ]
    zombies = [
        row
        for row in cast(list[Row], lanes["gitLanes"])
        if row["status"] == "still_open"
        and row["branch"]
        and row["branch"] not in {"main", "master"}
        and (
            row["createdAtMs"] is None or cast(int, row["createdAtMs"]) <= scope.end_ms
        )
    ]
    oldest = min(
        (
            cast(int, row["createdAtMs"])
            for row in zombies
            if row["createdAtMs"] is not None
        ),
        default=None,
    )
    shown = sorted(
        (b for b in bursts if b.thread in selected), key=lambda b: (-b.start, b.thread)
    )
    incidents = sorted(
        collisions.items(),
        key=lambda item: (-item[0][2], item[0][1], item[0][0], item[0][3]),
    )
    return {
        "bursts": [b.wire() for b in shown[:120]],
        "collisions": [
            {
                "relPath": path,
                "worktreeKey": key,
                "startMs": start,
                "endMs": end,
                "threadIds": sorted(threads),
            }
            for (path, key, start, end), threads in incidents
        ],
        "alarms": {
            "readOnlyCount": len(read_only),
            "readOnlyRate": ratio(len(read_only), len(lanes_by_thread)),
            "readOnlyCi95": _ci(len(read_only), len(lanes_by_thread)),
            "readOnlyThreadIds": read_only,
            "openZombieCount": len(zombies),
            "openZombieOldestHours": (scope.end_ms - oldest) / 3_600_000
            if oldest is not None
            else None,
            "openZombieThreadIds": list(
                dict.fromkeys(row["threadId"] for row in zombies if row["threadId"])
            ),
            "collisionCount": len(incidents),
        },
    }


type Clock = list[tuple[int, int | None]]
type PrimaryClocks = dict[str, list[tuple[int, str, int | None, int | None]]]
type Call = tuple[int, str, str | None, str | None, str | None, str | None, bool]
type Counts = tuple[int, int, int, int, int]
type Events = list[tuple[int, int, int, int]]
type ContextStream = tuple[str, str, str, Clock, list[Call]]


def _context_inputs(
    db: sqlite3.Connection,
    scope: Scope,
    selected: list[Session],
    primary_clocks: PrimaryClocks,
) -> dict[str, list[ContextStream]]:
    t3_aliases = {
        t3["thread_id"]: s["threadId"]
        for s in selected
        if not s["is_t3"] and (t3 := s["t3"]) is not None
    }
    clocks: dict[str, dict[str, Clock]] = {source: {} for source in CLOCK_SOURCES}
    variants: dict[str, dict[str, tuple[int, str]]] = {
        source: {} for source in CLOCK_SOURCES
    }

    def observe(
        session: str,
        tid: str,
        observations: list[tuple[int, str, int | None, int | None]],
    ) -> None:
        times, _, direct, native = zip(*observations)
        for source, tokens in zip(CLOCK_SOURCES, (direct, native)):
            n = sum(value is not None and value > 0 for value in tokens)
            previous = variants[source].get(session)
            if n and (
                previous is None
                or (n, tid == session, tid)
                > (previous[0], previous[1] == session, previous[1])
            ):
                variants[source][session] = n, tid
                clocks[source][session] = list(zip(times, tokens))

    for tid, observations in primary_clocks.items():
        observe(tid, tid, observations)

    if t3_aliases:
        query = db.execute(
            """SELECT s.thread_id,s.started_at_ms+coalesce(s.duration_ms,0) AS ended,s.span_id,
                      IIF(s.kind='llm',nullif(s.context_total_tokens,0),NULL)
                 FROM json_each(:aliases) j CROSS JOIN spans s ON s.thread_id=j.value
                WHERE s.started_at_ms BETWEEN :start AND :end AND ended<=:end
                  AND s.kind IN ('llm','compaction')
                ORDER BY s.thread_id,ended,s.span_id""",
            scope.params() | {"aliases": json.dumps(list(t3_aliases))},
        )
        query.row_factory = None
        for tid, group in groupby(query, key=lambda row: row[0]):
            observe(
                t3_aliases[tid],
                tid,
                [(at, sid, tokens, None) for _, at, sid, tokens in group],
            )

    col = optional(db, "spans", "s.")
    stream_ids = {tid for group in variants.values() for _, tid in group.values()}
    db.execute("CREATE TEMP TABLE v3_tool_streams(id TEXT PRIMARY KEY) WITHOUT ROWID")
    db.executemany(
        "INSERT INTO v3_tool_streams VALUES (?)", ((tid,) for tid in stream_ids)
    )
    calls: dict[str, list[Call]] = {}
    query = db.execute(
        f"""SELECT s.thread_id,s.started_at_ms+coalesce(s.duration_ms,0) AS ended,s.span_id,
                   s.tool_name,s.tool_args_hash,s.error_hash,{col("result_hash")},{_failure_predicate(db)}
              FROM v3_tool_streams j CROSS JOIN spans s ON s.thread_id=j.id
             WHERE s.started_at_ms BETWEEN :start AND :end AND ended<=:end
               AND s.kind IN ('tool','tool_substep')
             ORDER BY j.id""",
        scope.params(),
    )
    query.row_factory = None
    for tid, group in groupby(query, key=lambda row: row[0]):
        calls[tid] = sorted((row[1:] for row in group), key=lambda row: row[:2])

    return {
        source: [
            (
                session,
                tid,
                s["harness"] + "/" + s["role"],
                clocks[source][session],
                calls.get(tid, []),
            )
            for s in selected
            if (session := s["threadId"]) in variants[source]
            for _, tid in (variants[source][session],)
        ]
        for source in CLOCK_SOURCES
    }


def _band(tokens: int) -> int:
    return bisect_right((50_000, 100_000, 150_001), tokens)


def _counts(events: Events) -> Counts:
    return (
        (len(events), *(sum(column) for column in zip(*events)))
        if events
        else (0, 0, 0, 0, 0)
    )


@dataclass(slots=True)
class ClockRun:
    band: int
    previous: int | None
    positions: list[int] = field(default_factory=list)


def _local_events(calls: list[Call], echoes: dict[str, int]) -> Events:
    errors: dict[str, int] = {}
    fetches: dict[tuple[str, str], int] = {}
    times = [call[0] for call in calls] if echoes else []
    history: Events = []
    for index, (_, span, tool, args, error, result, failed) in enumerate(calls):
        within = index - LOOKBACK_CALLS
        repeated = duplicate = echo = False
        if error and error not in LEGACY_ERRORS:
            repeated = errors.get(error, -LOOKBACK_CALLS - 1) >= within
            errors[error] = index
        if tool and tool.lower() in FETCH_NAMES and args and result and not failed:
            key = args, result
            duplicate = fetches.get(key, -LOOKBACK_CALLS - 1) >= within
            fetches[key] = index
        if (prior := echoes.get(span)) is not None:
            echo = index - bisect_left(times, prior) <= LOOKBACK_CALLS
        history.append((int(bool(failed)), int(repeated), int(duplicate), int(echo)))
    return history


def _runs(clock: Clock, calls: list[Call]) -> list[ClockRun]:
    runs: list[ClockRun] = []
    markers = []
    previous_band = None
    previous_at = -CLOCK_LIFETIME_MS
    current = None
    for at, tokens in clock:
        band = _band(tokens) if tokens and tokens > 0 else None
        if band is None:
            current = None
        elif band != previous_band or at - previous_at > CLOCK_LIFETIME_MS:
            parent = current if at - previous_at <= CLOCK_LIFETIME_MS else None
            runs.append(ClockRun(band, parent))
            current = len(runs) - 1
        markers.append((at, current))
        previous_at, previous_band = at, band
    pos = 0
    observed_at, active = -CLOCK_LIFETIME_MS, None
    for i, call in enumerate(calls):
        at = call[0]
        while pos < len(markers) and markers[pos][0] < at:
            observed_at, active = markers[pos]
            pos += 1
        if active is not None and at - observed_at <= CLOCK_LIFETIME_MS:
            runs[active].positions.append(i)
    return runs


def _placebos(
    earlier: ClockRun,
    later: ClockRun,
    call_count: int,
    controls: list[tuple[int, str, Events]],
) -> tuple[float, ...] | None:
    target = later.positions[0] / call_count
    left, right = len(earlier.positions), len(later.positions)
    nearest = None
    low = bisect_left(controls, (call_count * 0.8, "", []))
    high = bisect_left(controls, (int(call_count * 1.2) + 1, "", []), lo=low)
    for n, tid, events in controls[low:high]:
        split = round(target * n)
        if split < left or split + right > n:
            continue
        key = abs(n - call_count), tid
        if nearest is None or key < nearest[0]:
            nearest = key, events, split
    if nearest is None:
        return None
    _, events, split = nearest
    a, b = _counts(events[split - left : split]), _counts(events[split : split + right])
    return tuple(100 * (b[i] / b[0] - a[i] / a[0]) for i in range(5))


def _mean_interval(values: list[float]) -> tuple[float | None, float | None]:
    if len(values) < 3:
        return None, None
    if min(values) == max(values):
        return values[0], values[0]
    random = Random(49_471)
    bootstrap = sorted(
        fmean(random.choices(values, k=len(values))) for _ in range(1000)
    )
    limits = quantiles(bootstrap, n=40, method="inclusive")
    return limits[0], limits[-1]


def _band_series(
    source: str, streams: list[ContextStream], echoes: dict[str, dict[str, int]]
) -> Row:
    totals = [[0] * 5 for _ in BAND_LABELS]
    transitions = defaultdict(list)
    controls = defaultdict(list)
    for session, stream, stratum, clock, calls in streams:
        if not calls:
            continue
        events = _local_events(calls, echoes.get(stream, {}))
        runs = _runs(clock, calls)
        for run in runs:
            for i, count in enumerate(_counts([events[p] for p in run.positions])):
                totals[run.band][i] += count
        pairs = {}
        crossed = (
            len({_band(tokens) for _, tokens in clock if tokens and tokens > 0}) > 1
        )
        for later in runs:
            if later.previous is None:
                continue
            earlier = runs[later.previous]
            if later.band == earlier.band:
                continue
            if later.band == earlier.band + 1:
                pairs.setdefault(later.band, (earlier, later))
        if not crossed and len(calls) >= 20 and any(run.positions for run in runs):
            controls[stratum].append((len(calls), session, events))
        for band, (earlier, later) in pairs.items():
            if min(len(earlier.positions), len(later.positions)) < 10:
                continue
            a = _counts([events[p] for p in earlier.positions])
            b = _counts([events[p] for p in later.positions])
            transitions[band].append((stratum, len(calls), earlier, later, a, b))
    for pool in controls.values():
        pool.sort(key=lambda row: row[:2])

    bands = [
        {
            "label": label,
            "lowerTokens": BAND_LIMITS[i],
            "upperTokens": BAND_LIMITS[i + 1],
            "toolCalls": counts[0],
            **{
                metric: ratio(100 * counts[j], counts[0])
                for j, metric in enumerate(BAND_METRICS, 1)
            },
        }
        for i, (label, counts) in enumerate(zip(BAND_LABELS, totals))
    ]
    contrasts = []
    for i, boundary in enumerate(BAND_LIMITS[1:-1], 1):
        pairs = transitions[i]
        placebos = [
            p
            for stratum, n, a, b, _, _ in pairs
            if (p := _placebos(a, b, n, controls[stratum])) is not None
        ]
        for j, metric in enumerate(BAND_METRICS, 1):
            earlier = [100 * a[j] / a[0] for _, _, _, _, a, _ in pairs]
            later = [100 * b[j] / b[0] for _, _, _, _, _, b in pairs]
            deltas = [b - a for a, b in zip(earlier, later)]
            low, high = _mean_interval(deltas)
            contrasts.append(
                {
                    "boundaryTokens": boundary,
                    "metric": metric,
                    "nPairs": len(pairs),
                    "earlierMean": fmean(earlier) if earlier else None,
                    "laterMean": fmean(later) if later else None,
                    "meanDelta": fmean(deltas) if deltas else None,
                    "ci95Low": low,
                    "ci95High": high,
                    "placeboDelta": fmean(p[j] for p in placebos) if placebos else None,
                    "sparse": len(pairs) < 20,
                }
            )
    return {
        "source": source,
        "sessionsWithClock": len(streams),
        "coverageNote": CLOCK_SOURCES[source],
        "bands": bands,
        "contrasts": contrasts,
        "exploratory": True,
    }


def _context(
    streams: dict[str, list[ContextStream]],
    labels: dict[str, Row],
    echoes: dict[str, dict[str, int]],
) -> Row:
    measured: dict[str, Clock] = {}
    for clock_source in streams.values():
        for tid, _, _, clock, _ in clock_source:
            measured.setdefault(tid, clock)
    sediment = []
    simulated = [[0, 0] for _ in THRESHOLDS]
    for tid, clock in measured.items():
        valid = [tokens for _, tokens in clock if tokens and tokens > 0]
        peak, total = max(valid), valid[-1]
        sediment.append(
            {
                **labels[tid],
                "threadId": tid,
                "snapshotTotalTokens": total,
                # The ingest store has no resident attribution counters.
                "startupTokens": None,
                "toolCarryTokens": None,
                "conversationTokens": None,
                "unattributedTokens": total,
                "overAttributedTokens": 0,
            }
        )
        down = None
        crossings = [0] * len(THRESHOLDS)
        for _, tokens in clock:
            if tokens and tokens > 0 and down is not None and tokens > down:
                for i in range(
                    bisect_left(THRESHOLDS, down), bisect_left(THRESHOLDS, tokens)
                ):
                    crossings[i] += 1
            down = tokens if tokens and tokens > 0 else None
        for i, threshold in enumerate(THRESHOLDS):
            simulated[i][0] += peak > threshold
            simulated[i][1] += crossings[i]
    sediment.sort(
        key=lambda row: (-cast(int, row["snapshotTotalTokens"]), str(row["threadId"]))
    )
    return {
        "sediment": sediment[:25],
        "thresholdSimulation": [
            {
                "thresholdTokens": threshold,
                "threadsOver": reached,
                "totalMeasuredThreads": len(measured),
                "shareOver": ratio(reached, len(measured)),
                "crossings": crossings,
            }
            for threshold, (reached, crossings) in zip(THRESHOLDS, simulated)
        ],
        "withinThreadBands": [
            _band_series(source, streams[source], echoes) for source in CLOCK_SOURCES
        ],
    }


def _drivers(explorer: Row) -> list[Row]:
    metrics = cast(tuple[str, ...], explorer["metrics"])
    matrix = cast(list[list[Row]], explorer["spearman"])
    pairs = [
        {"xMetric": x, "yMetric": metrics[j], **matrix[i][j]}
        for i, x in enumerate(metrics)
        for j in range(i + 1, len(metrics))
        if matrix[i][j]["rho"] is not None
    ]
    pairs.sort(
        key=lambda row: (
            -abs(cast(float, row["rho"])),
            -cast(int, row["n"]),
            str(row["xMetric"]),
            str(row["yMetric"]),
        )
    )
    return pairs[:12]


def _median(values: Iterable[float | None]) -> float | None:
    observed = [v for v in values if v is not None]
    return median(observed) if observed else None


def _models(records: list[Row], chains: list[Row]) -> list[Row]:
    models: dict[str, list[Row]] = defaultdict(list)
    for row in records:
        if model := cast(str | None, row["model"]):
            models[model].append(row)
    reviewed = Counter(chain["implementer"] for chain in chains)
    clean = Counter(
        chain["implementer"] for chain in chains if chain["outcome"] == "clean"
    )
    return [
        {
            "model": model,
            "threads": len(group),
            "medianCarryPer100Loc": _median(
                100 * cast(float, row["carryCostTokens"]) / cast(float, row["grossLoc"])
                for row in group
                if cast(float, row["grossLoc"] or 0) > 0
            ),
            "medianReworkRatio": _median(
                cast(float | None, row["reworkRatio"]) for row in group
            ),
            "cleanRate": ratio(clean[model], reviewed[model]),
            "cleanCi95": _ci(clean[model], reviewed[model]),
            "medianPeakContext": _median(
                cast(float | None, row["peakContextTokens"]) for row in group
            ),
        }
        for model, group in sorted(
            models.items(), key=lambda entry: (-len(entry[1]), entry[0])
        )
    ]


def _assignments(raw: object) -> tuple[bool, dict[str, str]]:
    active = not isinstance(raw, dict) or raw.get("active") is not False
    if isinstance(raw, dict) and "assignments" in raw:
        raw = raw["assignments"]
    if isinstance(raw, dict):
        entries = raw.items()
    elif isinstance(raw, list):
        entries = (
            (entry.get("chainId", entry.get("reviewChainId")), entry.get("arm"))
            for entry in raw
            if isinstance(entry, dict)
        )
    else:
        entries = ()
    assignments = {
        key: arm for key, arm in entries if isinstance(key, str) and arm in ARMS
    }
    return active and bool(assignments), assignments


def _e4(chains: list[Row], observations: list[Row], locations: Iterable[Path]) -> Row:
    source_present = active = False
    assignments: dict[str, str] = {}
    for location in dict.fromkeys(locations):
        path = location / "e4-assignments.json"
        if path.is_file():
            source_present = True
            try:
                active, assignments = _assignments(
                    json.loads(path.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError):
                pass
            break
    by_arm: dict[str, list[Row]] = defaultdict(list)
    for chain in chains:
        if arm := assignments.get(cast(str, chain["chainId"])):
            by_arm[arm].append(chain)
    post_review = {
        row["threadId"]: cast(float, row["netLoc"])
        for row in observations
        if row.get("netLoc") is not None
    }

    def chain_loc(chain: Row) -> float | None:
        measured = [
            post_review[tid]
            for tid in cast(list[str], chain["threadIds"])
            if tid in post_review
        ]
        return sum(measured) if measured else None

    return {
        "active": active,
        "sourcePathPresent": source_present,
        "arms": [
            {
                "arm": arm,
                "chains": len(group),
                "cleanRate": ratio(
                    sum(chain["outcome"] == "clean" for chain in group), len(group)
                ),
                "medianRounds": _median(cast(int, chain["rounds"]) for chain in group),
                "postReviewLocMedian": _median(map(chain_loc, group)),
            }
            for arm in ARMS
            for group in (by_arm[arm],)
        ],
    }


def _comparisons(records: list[Row], chains: list[Row], explorer: Row, e4: Row) -> Row:
    return {"drivers": _drivers(explorer), "models": _models(records, chains), "e4": e4}


def _places(
    sessions: list[Session], canonical_repos: dict[str, str]
) -> dict[str, tuple[str, str, str | None, str]]:
    places = {}
    for s in sessions:
        tid, branch = s["threadId"], s["branch"]
        repo = canonical_repos.get(tid) or s["project"] or s["root"]
        # A workspace without a known branch can still be identified by its root.
        if repo and (s["root"] or branch):
            key = json.dumps(
                [repo, s["root"] or branch, branch],
                separators=(",", ":"),
                ensure_ascii=False,
            )
            places[tid] = (repo, key, branch, s["title"])
    return places


def _echo_spans(writes: list[Write]) -> dict[str, dict[str, int]]:
    echoes: dict[str, dict[str, int]] = defaultdict(dict)
    for w in writes:
        if w.echo_from is not None:
            current = echoes[w.thread].get(w.span, w.echo_from)
            echoes[w.thread][w.span] = max(current, w.echo_from)
    return echoes


def _context_echoes(
    db: sqlite3.Connection,
    scope: Scope,
    streams: dict[str, list[ContextStream]],
    production: list[Write],
) -> dict[str, dict[str, int]]:
    aliases = {
        tid
        for session, tid, _, _, calls in streams["direct_context"]
        if tid != session and calls
    }
    alias_writes = (
        [
            Write(tid, span, path, cls, at, at, None, None)
            for tid, span, path, cls, at in db.execute(
                f"""SELECT DISTINCT f.thread_id,f.span_id,f.rel_path,f.file_class,s.started_at_ms
                 FROM json_each(:aliases) j CROSS JOIN span_file_ops f ON f.thread_id=j.value
                 JOIN spans s ON s.span_id=f.span_id
                WHERE f.op IN {WRITES} AND f.file_class='prod' AND s.kind<>'checkpoint'
                  AND s.started_at_ms BETWEEN :start AND :end AND f.rel_path NOT GLOB '$external/*'
                ORDER BY f.thread_id,s.started_at_ms,f.span_id,f.rel_path""",
                scope.params() | {"aliases": json.dumps(sorted(aliases))},
            )
            if _legacy_file_class(path, cls) == "prod"
        ]
        if aliases
        else []
    )
    _write_history(db, scope, alias_writes, {})
    echoes = _echo_spans(production + alias_writes)
    for tid, span, parent in db.execute(
        """SELECT s.thread_id,s.span_id,s.parent_span_id
             FROM json_each(?) j CROSS JOIN spans s ON s.span_id=j.value
            WHERE s.parent_span_id IS NOT NULL AND s.kind NOT IN ('tool','tool_substep')""",
        (json.dumps([span for by_span in echoes.values() for span in by_span]),),
    ):
        previous = echoes[tid][span]
        echoes[tid][parent] = max(echoes[tid].get(parent, previous), previous)
    return echoes


def dashboard_v3(
    db: sqlite3.Connection,
    scope: Scope,
    sessions: list[Session],
    selected: list[Session],
    aliases: dict[str, Session],
    records: list[Row],
    observations: list[Row],
    lanes: Row,
    explorer: Row,
    primary_clocks: PrimaryClocks,
    *,
    overlay: Path | None,
    data_dir: Path | None,
) -> Row:
    review_rows = _review_rows(db, scope, aliases)
    reviews, chains = _reviews(review_rows, scope.end_ms)
    blockers = _blocker_windows(review_rows, sessions, aliases)
    writes = _write_events(db, scope)
    selected_ids = {s["threadId"] for s in selected}
    production = [
        w for w in writes if w.thread in selected_ids and w.file_class == "prod"
    ]
    _write_history(db, scope, production, blockers)
    labels = {
        s["threadId"]: {
            "label": s["title"],
            "harness": s["harness"],
            "model": s["model"],
            "compactions": row["compactions"],
        }
        for s, row in zip(selected, records)
    }
    canonical_repos = _workspace_keys(db, aliases)
    repos = {
        s["threadId"]: repo
        for s in selected
        if (repo := canonical_repos.get(s["threadId"]) or s["project"])
    }
    streams = _context_inputs(db, scope, selected, primary_clocks)
    return {
        "reviews": reviews,
        "context": _context(
            streams, labels, _context_echoes(db, scope, streams, production)
        ),
        "worktrees": _worktrees(
            writes, _places(sessions, canonical_repos), lanes, scope, selected_ids
        ),
        "files": _files(
            [w for w in writes if w.thread in selected_ids], repos, scope.end_ms
        ),
        "comparisons": _comparisons(
            records,
            chains,
            explorer,
            _e4(
                chains,
                [
                    {**row, "threadId": session["threadId"]}
                    if (session := aliases.get(cast(str, row["threadId"])))
                    else row
                    for row in observations
                ],
                (path for path in (overlay, data_dir) if path is not None),
            ),
        ),
    }


def _fixture_context(
    fixture: Row, records: list[Row]
) -> tuple[dict[str, list[ContextStream]], dict[str, Row]]:
    context = cast(Row, fixture["v2ContextPareto"])
    # Use the full fixture cohort when the caller provides it.
    examples = cast(list[Row], fixture.get("v3Contexts", context["sawtooth"]))
    labels: dict[str, Row] = {}
    streams: dict[str, list[ContextStream]] = {source: [] for source in CLOCK_SOURCES}
    by_id = {row["threadId"]: row for row in records}
    for example in examples:
        tid, harness = cast(str, example["threadId"]), cast(str, example["harness"])
        points = cast(list[Row], example["points"])
        compactions = cast(list[int], example["compactionTimestampsMs"])
        labels[tid] = {
            "label": example["title"],
            "harness": harness,
            "model": example["model"],
            "compactions": len(compactions),
        }
        clock: Clock = sorted(
            [
                (cast(int, p["atMs"]), cast(int | None, p["contextTotalTokens"]))
                for p in points
            ]
            + [(at, None) for at in compactions],
            key=lambda item: item[0],
        )
        if not any(value and value > 0 for _, value in clock):
            continue
        calls: list[Call] = []
        for i, point in enumerate(points):
            at = cast(int, point["atMs"])
            for j in range(12):
                failed = j < i // 2
                calls.append(
                    (
                        at + (j + 1) * 1000,
                        f"{tid}-band-{i}-{j}",
                        "read_file" if not failed else "verify",
                        str(j % 4),
                        "example-error" if failed else None,
                        "example-result" if not failed else None,
                        failed,
                    )
                )
        role = by_id.get(tid, {}).get("role", "main_root")
        stream = (tid, tid, f"{harness}/{role}", clock, calls)
        streams["direct_context"].append(stream)
        if harness == "claude_code":
            native_clock = [
                (at, value + 5000 if value else None) for at, value in clock
            ]
            streams["native_input_accounting"].append(
                (tid, tid, f"{harness}/{role}", native_clock, calls)
            )
    return streams, labels


def dashboard_fixture_v3(fixture: Row, lanes: Row, explorer: Row) -> Row:
    records = cast(list[Row], fixture["records"])
    legacy_reviews = cast(list[Row], fixture["reviews"])
    evidence = cast(list[Row], fixture.get("v3Reviews", legacy_reviews))
    as_of = cast(int, fixture.get("v3AsOfMs") or max(map(_latest, evidence), default=0))
    reviews, chains = _reviews(
        [
            {
                "chainId": None,
                "roundSource": None,
                "newBlockers": None,
                "outcome": None,
                "reviewer": row.get("reviewerModel", "unknown"),
                "implementer": None,
                **row,
                "inWindow": True,
            }
            for row in evidence
        ],
        as_of,
    )
    streams, labels = _fixture_context(fixture, records)
    places = {
        cast(str, row["threadId"]): (
            cast(str, row["repoKey"]),
            cast(str, row["worktreeKey"]),
            cast(str | None, row["branch"]),
            cast(str, row["label"]),
        )
        for row in cast(list[Row], fixture.get("v3Places", []))
    }
    writes = [Write(*event) for event in cast(list[tuple], fixture.get("v3Writes", []))]
    writes.sort(key=lambda w: (w.thread, w.at, w.span, w.path))
    selected = {cast(str, row["threadId"]) for row in records}
    scope = Scope(0, as_of)
    return {
        "reviews": reviews,
        "context": _context(streams, labels, _echo_spans(writes)),
        "worktrees": _worktrees(writes, places, lanes, scope, selected),
        "files": _files(
            writes, {tid: repo for tid, (repo, _, _, _) in places.items()}, scope.end_ms
        ),
        "comparisons": _comparisons(
            records, chains, explorer, _e4(chains, legacy_reviews, ())
        ),
    }
