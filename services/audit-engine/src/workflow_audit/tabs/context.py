import json
import sqlite3
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from itertools import groupby
from pathlib import Path
from statistics import fmean
from typing import NamedTuple

from ..db import Scope, load_sessions
from ..stats import paired_mean_delta_ci, wilson

_BOUNDARY = 150_000
_BOUNDS = (0, 50_000, 100_000, _BOUNDARY, None)
_CLOCKS = {1: "direct", 0: "native"}
_METRICS = ("failure", "errorRepeat", "exactRetry")
_THRESHOLDS = range(80_000, 200_001, 10_000)

type Counts = Counter[tuple[str, bool]]
type Event = tuple[
    str,
    str,
    int,
    int | None,
    int | None,
    int,
    int,
    int | None,
    str | None,
    str | None,
    str | None,
]


class Peak(NamedTuple):
    tokens: int
    clock: int
    source: str


def _events(
    db: sqlite3.Connection, scope: Scope, threads: Iterable[str]
) -> sqlite3.Cursor:
    # Read prior history for the lookback. At equal timestamps, tools precede clocks.
    cursor = db.execute(
        """SELECT t.canonical_thread_id,s.thread_id,s.started_at_ms,s.context_tokens,
                  s.context_direct,s.kind='tool',s.is_verify,s.exit_code,
                  s.error_hash,s.tool_args_hash,s.result_hash
           FROM threads t JOIN spans s USING(thread_id)
           WHERE t.canonical_thread_id IN (SELECT value FROM json_each(:threads))
             AND s.started_at_ms<=:end
             AND (s.kind='tool' OR (s.context_tokens>0 AND s.context_direct IN (0,1)))
           ORDER BY t.canonical_thread_id,s.started_at_ms,s.kind<>'tool',s.span_id""",
        {"threads": json.dumps(list(threads)), "end": scope.end_ms},
    )
    cursor.row_factory = None
    return cursor


def _band(tokens: int) -> int:
    if tokens > _BOUNDARY:
        return 3
    if tokens >= 100_000:
        return 2
    return int(tokens >= 50_000)


def _session(
    events: Iterable[Event],
    start_ms: int,
    calls_above: Counter[int],
    crossings: Counter[int],
    affected: Counter[int],
) -> tuple[dict[tuple[int, int], Counts], dict[int, Peak]]:
    bands: dict[tuple[int, int], Counts] = defaultdict(Counter)
    peaks: dict[int, Peak] = {}
    previous: dict[int, int] = {}
    history: deque[tuple[str | None, tuple[str, str] | None]] = deque(maxlen=20)
    tokens = clock = 0
    age = 30
    thresholds_hit: set[int] = set()
    for _, source, at, size, direct, tool, verify, code, error, args, result in events:
        if not tool:
            assert size is not None and direct is not None
            tokens, clock, age = size, direct, 0
            if at >= start_ms:
                if clock not in peaks or size > peaks[clock].tokens:
                    peaks[clock] = Peak(size, clock, source)
                for threshold in _THRESHOLDS:
                    if size <= threshold:
                        break
                    calls_above[threshold] += 1
                    crossings[threshold] += previous.get(clock, 0) <= threshold
                    thresholds_hit.add(threshold)
            previous[clock] = size
            continue
        age += 1
        retry = (args, result) if args is not None and result is not None else None
        if at >= start_ms and age <= 30:
            counts = bands[clock, _band(tokens)]
            counts["toolCalls", True] += 1
            # Each rate counts only calls on which its event can be observed.
            if verify == 1 and code is not None:
                counts["failure", code != 0] += 1
            if error is not None:
                counts["errorRepeat", any(error == old for old, _ in history)] += 1
            if retry is not None:
                counts["exactRetry", any(retry == old for _, old in history)] += 1
        history.append((error, retry))
    affected.update(thresholds_hit)
    return bands, peaks


def _fraction(counts: Counts, metric: str) -> tuple[int, int]:
    hits = counts[metric, True]
    return hits, hits + counts[metric, False]


def _contrast(pairs: list[tuple[float, float]]) -> dict[str, object]:
    low, high = paired_mean_delta_ci(pairs)
    return {
        "boundaryTokens": _BOUNDARY,
        "nPairs": len(pairs),
        "earlierMean": fmean(a for a, _ in pairs) if pairs else None,
        "laterMean": fmean(b for _, b in pairs) if pairs else None,
        "meanDelta": fmean(b - a for a, b in pairs) if pairs else None,
        "ciLow": low,
        "ciHigh": high,
        "sparse": len(pairs) < 20,
    }


def _accumulate(
    bands: dict[tuple[int, int], Counts],
    totals: dict[tuple[int, int], Counts],
    pairs: dict[tuple[int, str], list[tuple[float, float]]],
) -> None:
    for key, counts in bands.items():
        totals[key].update(counts)
        totals[key]["sessions", True] += 1
    for clock in _CLOCKS:
        earlier = sum((bands.get((clock, i), Counter()) for i in range(3)), Counter())
        later = bands.get((clock, 3), Counter())
        for metric in _METRICS:
            a, n = _fraction(earlier, metric)
            b, m = _fraction(later, metric)
            if n >= 3 and m >= 3:
                pairs[clock, metric].append((a / n, b / m))


def _sediment(
    db: sqlite3.Connection, scope: Scope, thread_id: str, peak: Peak
) -> dict[str, object]:
    # Residency follows the measured stream. Outputs become visible on completion.
    rows = db.execute(
        """WITH timeline AS (
             SELECT started_at_ms AS at,span_id,
                    CASE WHEN kind='compaction' THEN 0 ELSE 1 END AS event,
                    context_tokens AS tokens,0 AS output
             FROM spans WHERE thread_id=:source
               AND (kind='compaction' OR (context_direct=:clock AND context_tokens>0))
             UNION ALL
             SELECT started_at_ms+coalesce(duration_ms,0),span_id,2,
                    CASE WHEN kind='llm' THEN 0 ELSE result_tokens_est END,
                    CASE WHEN kind='llm' THEN output_tokens ELSE 0 END
             FROM spans s WHERE thread_id=:source
               AND (kind='llm' AND output_tokens>0
                    OR kind IN ('tool','tool_substep','system') AND result_tokens_est>0)
               AND NOT (kind='tool_substep' AND EXISTS (
                 SELECT 1 FROM spans p WHERE p.span_id=s.parent_span_id AND p.result_tokens_est>0))
           )
           SELECT at,event,tokens,output FROM timeline WHERE at<=:end
           ORDER BY at,event,span_id""",
        scope.params() | {"source": peak.source, "clock": peak.clock},
    )
    points, compactions = [], []
    pending = None
    last = None
    results = assistant = 0
    for at, event, tokens, output in rows:
        if event == 2:
            results += tokens
            assistant += output
        elif event == 0:
            results = assistant = 0
            pending = None
            if at >= scope.start_ms:
                pending = {"atMs": at, "beforeTokens": last, "afterTokens": None}
                compactions.append(pending)
            last = None
        else:
            if pending is not None:
                pending["afterTokens"] = tokens
                pending = None
            last = tokens
            if at >= scope.start_ms:
                known = results + assistant
                points.append(
                    {
                        "atMs": at,
                        "totalTokens": tokens,
                        "toolResults": results,
                        "assistantOutput": assistant,
                        "unattributed": max(0, tokens - known),
                        "overAttributed": max(0, known - tokens),
                    }
                )
    return {
        "threadId": thread_id,
        "direct": bool(peak.clock),
        "points": points,
        "compactions": compactions,
    }


def _wire_band(counts: Counts, index: int) -> dict[str, object]:
    return {
        "lowerTokens": _BOUNDS[index],
        "upperTokens": _BOUNDS[index + 1],
        "sessions": counts["sessions", True],
        "toolCalls": counts["toolCalls", True],
        **{metric: wilson(*_fraction(counts, metric)) for metric in _METRICS},
    }


def load(
    db: sqlite3.Connection, scope: Scope, overlay: Path, focus: str | None
) -> dict[str, object]:
    sessions = {
        tid: session
        for tid, session in load_sessions(db, scope, overlay).items()
        if session.active and scope.matches(session)
    }
    totals: dict[tuple[int, int], Counts] = defaultdict(Counter)
    pairs: dict[tuple[int, str], list[tuple[float, float]]] = defaultdict(list)
    calls_above: Counter[int] = Counter()
    crossings: Counter[int] = Counter()
    affected: Counter[int] = Counter()
    clock_coverage: Counter[int] = Counter()
    peaks: dict[str, Peak] = {}
    for tid, events in groupby(_events(db, scope, sessions), key=lambda row: row[0]):
        bands, measured = _session(
            events, scope.start_ms, calls_above, crossings, affected
        )
        _accumulate(bands, totals, pairs)
        clock_coverage.update(measured.keys())
        if measured:
            peaks[tid] = max(measured.values())
    top = sorted(peaks, key=lambda tid: (-peaks[tid].tokens, tid))[:30]
    target = focus if focus is not None else next(iter(top), None)
    return {
        "window": scope.wire(),
        "coverage": {
            "threads": len(sessions),
            "direct": clock_coverage[1],
            "native": clock_coverage[0],
            "unclocked": len(sessions) - len(peaks),
        },
        "bands": {
            name: [_wire_band(totals[clock, i], i) for i in range(4)]
            for clock, name in _CLOCKS.items()
        },
        "contrasts": {
            name: {metric: _contrast(pairs[clock, metric]) for metric in _METRICS}
            for clock, name in _CLOCKS.items()
        },
        "simulation": [
            {
                "thresholdTokens": threshold,
                "threadsAffected": affected[threshold],
                "callsAbove": calls_above[threshold],
                "crossings": crossings[threshold],
            }
            for threshold in _THRESHOLDS
        ],
        "threads": [
            {
                **sessions[tid].label(),
                "model": sessions[tid].model or "",
                "peakTokens": peaks[tid].tokens,
                "direct": bool(peaks[tid].clock),
            }
            for tid in top
        ],
        "sediment": _sediment(db, scope, target, peaks[target])
        if target is not None and target in peaks
        else None,
    }
