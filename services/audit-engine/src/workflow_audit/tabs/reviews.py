import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import TypedDict

from ..db import Scope, Session, base_model, load_sessions
from ..stats import Rate, wilson

_DECIDED = {"clean", "blocker"}
_MIN_REVIEWER_CHAINS = 20


class Chain(TypedDict):
    chainId: str
    threadId: str
    title: str
    projectName: str
    implementerModel: str
    reviewerModel: str
    rounds: int
    clean: bool
    closedUnclean: bool
    open: bool
    newBlockers: int
    fromMarker: bool
    startedAtMs: int


def chain_view(
    history: list[sqlite3.Row], review: sqlite3.Row, sessions: dict[str, Session]
) -> Chain:
    thread = sessions.get(review["review_id"])
    parent = sessions.get(review["owner_id"])
    label = thread.label() if thread else {}
    outcome = review["chain_outcome"]
    return Chain(
        chainId=review["review_chain_id"],
        threadId=label.get("threadId", review["review_id"]),
        title=label.get("title", "Untitled thread"),
        projectName=(parent.label()["projectName"] if parent else "")
        or label.get("projectName", ""),
        implementerModel=base_model(review["implementer_model"])
        or (parent.model if parent else None)
        or "",
        reviewerModel=base_model(review["reviewer_model"])
        or (thread.model if thread else None)
        or "",
        rounds=max(row["round_index"] for row in history),
        clean=outcome == "clean",
        closedUnclean=outcome == "closed_unclean",
        open=outcome == "open",
        newBlockers=sum(row["new_blockers_r2_plus"] or 0 for row in history),
        fromMarker=any(row["round_source"] == "marker" for row in history),
        startedAtMs=min(row["start"] for row in history),
    )


def _staircase(chains: list[Chain]) -> list[dict[str, object]]:
    by_round: dict[int, list[Chain]] = defaultdict(list)
    for chain in chains:
        by_round[min(chain["rounds"], 4)].append(chain)
    cumulative = 0
    entering = len(chains)
    staircase: list[dict[str, object]] = []
    for index, label in enumerate(("R1", "R2", "R3", "R4+"), start=1):
        ended = by_round[index]
        clean = sum(chain["clean"] for chain in ended)
        cumulative += clean
        staircase.append(
            {
                "round": label,
                "entered": entering,
                "clean": clean,
                "closedUnclean": sum(chain["closedUnclean"] for chain in ended),
                "open": sum(chain["open"] for chain in ended),
                "cumClean": wilson(cumulative, len(chains)),
            }
        )
        entering -= len(ended)
    return staircase


def _blocker_share(measurements: list[bool | None]) -> Rate:
    positives = measurements.count(True)
    return wilson(positives, positives + measurements.count(False))


def _raised_blockers(history: list[sqlite3.Row]) -> bool | None:
    later = [row["new_blockers_r2_plus"] for row in history if row["round_index"] >= 2]
    # One recorded blocker is conclusive. A negative needs all later rounds measured.
    if any(later):
        return True
    return None if None in later else False


def review_data(db: sqlite3.Connection, scope: Scope, sessions: dict[str, Session]):
    history: dict[str, list[sqlite3.Row]] = defaultdict(list)
    decided: dict[str, sqlite3.Row] = {}
    reviews = with_verdict = 0
    for row in db.execute(
        """SELECT r.*,coalesce(t.canonical_thread_id,r.thread_id) AS review_id,
                  coalesce(p.canonical_thread_id,t.canonical_thread_id,r.thread_id) AS owner_id,
                  coalesce(r.started_at_ms,t.started_at_ms,r.completed_at_ms,0) AS start,
                  coalesce(r.completed_at_ms,r.started_at_ms,t.started_at_ms,0) AS at
           FROM review_outcomes r
           LEFT JOIN threads t ON t.thread_id=r.thread_id
           LEFT JOIN threads p ON p.thread_id=coalesce(r.parent_thread_id,t.parent_thread_id)
           WHERE at<=?
           ORDER BY at,r.thread_id""",
        (scope.end_ms,),
    ):
        chain_id = row["review_chain_id"]
        if chain_id and row["round_index"] is not None:
            history[chain_id].append(row)
        if row["at"] < scope.start_ms:
            continue
        owner = sessions.get(row["owner_id"]) or sessions.get(row["review_id"])
        if not scope.matches(owner or Session(row["owner_id"], "")):
            continue
        reviews += 1
        if row["verdict"] in _DECIDED:
            with_verdict += 1
            if chain_id and row["round_index"] is not None:
                decided[chain_id] = row

    return history, decided, reviews, with_verdict


def load(db: sqlite3.Connection, scope: Scope, overlay: Path) -> dict[str, object]:
    sessions = load_sessions(db, scope, overlay)
    history, decided, reviews, with_verdict = review_data(db, scope, sessions)
    # Earlier rounds provide chain history. Only a chain with a clear verdict
    # inside the window contributes to the visible cohort.
    chains = []
    eligible = []
    by_reviewer: dict[tuple[str, str], list[bool | None]] = defaultdict(list)
    for chain_id, review in decided.items():
        chain = chain_view(history[chain_id], review, sessions)
        chains.append(chain)
        if chain["rounds"] >= 2:
            raised = _raised_blockers(history[chain_id])
            eligible.append(raised)
            by_reviewer[review["reviewer_key"] or "", chain["reviewerModel"]].append(
                raised
            )
    chains.sort(key=lambda c: (-c["rounds"], -c["startedAtMs"], c["chainId"]))
    return {
        "window": scope.wire(),
        "coverage": {
            "reviews": reviews,
            "withVerdict": with_verdict,
            "hiddenUnclear": reviews - with_verdict,
            "chains": len(chains),
            "markerChains": sum(chain["fromMarker"] for chain in chains),
        },
        "staircase": _staircase(chains),
        "scopeCreep": {
            "all": _blocker_share(eligible),
            "byReviewer": [
                {
                    "reviewerKey": key,
                    "model": model,
                    "share": _blocker_share(group),
                    "sparse": len(group) - group.count(None) < _MIN_REVIEWER_CHAINS,
                }
                for (key, model), group in sorted(
                    by_reviewer.items(), key=lambda item: (-len(item[1]), item[0])
                )
            ],
        },
        "chains": chains[:50],
    }
