import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from json import dumps
from math import sqrt
from pathlib import Path
from statistics import median

from ..db import TOKENS, WRITES, Scope, Session, load_sessions
from ..stats import spearman, wilson
from .graph import forest, walk
from .reviews import Chain, chain_view, review_data

_DRIVERS = (
    "contextPeak",
    "reviewRounds",
    "worktree",
    "delegationDepth",
    "distinctFiles",
    "threadTokens",
)
_MIN = 20


def _metrics(db: sqlite3.Connection, scope: Scope, sessions: dict[str, Session]):
    params = {**scope.params(), "ids": dumps(list(sessions))}
    usage = {
        tid: (peak, tokens, tool)
        for tid, peak, tokens, tool in db.execute(
            f"""SELECT t.canonical_thread_id,max(nullif(context_tokens,0)),
                       sum({TOKENS}) FILTER (WHERE input_tokens IS NOT NULL OR output_tokens IS NOT NULL
                            OR cache_read_tokens IS NOT NULL OR cache_write_tokens IS NOT NULL),max(s.kind='tool')
                FROM threads t CROSS JOIN spans s ON s.thread_id=t.thread_id
                WHERE t.canonical_thread_id IN (SELECT value FROM json_each(:ids))
                  AND s.started_at_ms BETWEEN :start AND :end
                  AND (s.kind IN ('llm','tool') OR s.context_tokens>0)
                GROUP BY t.canonical_thread_id""",
            params,
        )
    }
    paths: dict[str, set[str]] = defaultdict(set)
    writes: dict[str, list[tuple[int, str]]] = defaultdict(list)
    rework = set()
    measured: set[tuple[str, str]] = set()
    for tid, span, path, loc, at in db.execute(
        f"""SELECT t.canonical_thread_id,f.span_id,f.rel_path,
                   f.lines_added+f.lines_deleted,s.started_at_ms
            FROM threads t CROSS JOIN span_file_ops f ON f.thread_id=t.thread_id
            JOIN spans s ON s.span_id=f.span_id
            WHERE t.canonical_thread_id IN (SELECT value FROM json_each(:ids))
              AND s.started_at_ms BETWEEN :start AND :end AND s.kind<>'checkpoint'
              AND f.op IN {WRITES} AND coalesce(s.exit_code,0)=0 AND coalesce(s.error_hash,'')=''
            ORDER BY s.started_at_ms,s.span_id,f.op_id""",
        params,
    ):
        if loc and path in paths[tid] and (span, path) not in measured:
            rework.add(tid)
        measured.add((span, path))
        paths[tid].add(path)
        if not writes[tid] or writes[tid][-1] != (at, span):
            writes[tid].append((at, span))
    # Friction counts repeated errors, duplicate fetches between writes, and measured rework.
    friction: Counter[str] = Counter(rework)
    seen = set()
    for tid, span, name, args, error, result, at in db.execute(
        """SELECT t.canonical_thread_id,s.span_id,lower(s.tool_name),s.tool_args_hash,
                  s.error_hash,s.result_hash,s.started_at_ms
           FROM threads t CROSS JOIN spans s ON s.thread_id=t.thread_id
           WHERE t.canonical_thread_id IN (SELECT value FROM json_each(:ids))
             AND s.started_at_ms BETWEEN :start AND :end
             AND s.kind IN ('tool','tool_substep')
             AND s.tool_args_hash<>'' AND s.tool_name<>''
             AND (s.error_hash<>'' OR (s.result_hash<>'' AND coalesce(s.exit_code,0)=0
               AND (lower(s.tool_name) IN ('read','read_file','read_text_file','get_file_contents',
                    'file_search','web_search','web_fetch','webfetch','fetch','search','grep','glob')
                    OR EXISTS (SELECT 1 FROM span_file_ops WHERE span_id=s.span_id AND op='read'))))""",
        params,
    ):
        if error:
            signal = (tid, name, args, error, None)
        else:
            trail = writes.get(tid, ())
            epoch = bisect_right(trail, (at, span))
            if epoch and trail[epoch - 1] == (at, span):
                continue
            signal = (tid, name, args, result, epoch)
        friction[tid] += signal in seen
        seen.add(signal)
    return usage, paths, friction


def _models(groups):
    strata, hits = Counter(), Counter()
    for members in groups.values():
        for stratum, hit in members:
            strata[stratum] += 1
            hits[stratum] += hit
    baseline = hits.total() / strata.total() if strata else 0
    return [
        _model(model, members, strata, hits, baseline)
        for model, members in sorted(
            groups.items(), key=lambda item: (-len(item[1]), item[0])
        )
        if model
    ]


def _model(model, members, strata, hits, baseline):
    observed = sum(hit for _, hit in members)
    expected = sum(
        hits[s] / strata[s] if strata[s] >= 10 else baseline for s, _ in members
    )
    spread = 1.959963984540054 / sqrt(expected) if expected else None
    return {
        "model": model,
        "threads": len(members),
        "observed": observed,
        "expected": expected,
        "ratio": observed / expected if expected else None,
        "low": max(0, 1 - spread) if spread is not None else None,
        "high": 1 + spread if spread is not None else None,
        "sparse": len(members) < _MIN,
    }


def _dyads(chains: list[Chain]):
    groups: dict[tuple[str, str], list[Chain]] = defaultdict(list)
    for chain in chains:
        groups[chain["implementerModel"], chain["reviewerModel"]].append(chain)
    return [
        {
            "implementerModel": implementer,
            "reviewerModel": reviewer,
            "chains": len(group),
            "cleanByR2": wilson(
                sum(c["clean"] and c["rounds"] <= 2 for c in group), len(group)
            ),
            "medianRounds": median(c["rounds"] for c in group),
            "sparse": len(group) < _MIN,
        }
        for (implementer, reviewer), group in sorted(
            groups.items(), key=lambda item: (-len(item[1]), item[0])
        )
    ]


def load(db: sqlite3.Connection, scope: Scope, overlay: Path) -> dict[str, object]:
    sessions = load_sessions(db, scope, overlay)
    selected = {tid: s for tid, s in sessions.items() if s.active and scope.matches(s)}
    usage, paths, friction = _metrics(db, scope, selected)
    parents, children, roles = forest(db, scope.end_ms, sessions)
    depths = {
        tid: depth
        for root in children.keys() - parents.keys()
        for tid, depth in walk(root, children)
    }
    history, decided, _, _ = review_data(db, scope, sessions)
    chains = []
    rounds: dict[str, int] = {}
    for key, row in decided.items():
        chain = chain_view(history[key], row, sessions)
        chains.append(chain)
        owner = row["owner_id"]
        rounds[owner] = max(rounds.get(owner, 0), chain["rounds"])
    pairs: dict[str, list[tuple[float, float]]] = defaultdict(list)
    groups = defaultdict(list)
    for tid in sorted(
        paths.keys() | friction.keys() | {t for t, u in usage.items() if u[2]}
    ):
        session = selected[tid]
        peak, tokens, _ = usage.get(tid, (None, None, 0))
        files = len(paths.get(tid, ()))
        depth = depths.get(tid, 0)
        values = (peak, rounds.get(tid, 0), int(session.worktree), depth, files, tokens)
        for name, value in zip(_DRIVERS, values, strict=True):
            if value is not None:
                pairs[name].append((value, friction[tid]))
        stratum = (
            roles.get(tid) or ("delegate" if depth else "root"),
            bisect_left((0, 3, 10), files),
        )
        groups[session.model].append((stratum, bool(friction[tid])))
    drivers = {}
    for name in _DRIVERS:
        n = len(pairs[name])
        rho, low, high = spearman(pairs[name])
        drivers[name] = {
            "rho": rho,
            "low": low,
            "high": high,
            "n": n,
            "sparse": n < _MIN,
        }
    return {
        "window": scope.wire(),
        "coverage": {"threads": len(selected), "chains": len(chains)},
        "drivers": drivers,
        "models": _models(groups),
        "dyads": _dyads(chains),
    }
