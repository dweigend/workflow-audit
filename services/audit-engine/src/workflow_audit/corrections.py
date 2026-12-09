from collections import defaultdict
from collections.abc import Iterator
from functools import partial

from workflow_audit_contracts import PolicyProfile, VerificationEvidence

from .config import Settings
from .governance import _profile_key, _revision, _signal, _text
from .telemetry import Signal, Snapshot, Span
from .topology import Forest

type ReviewKey = str | tuple[str, str, str]

_PREPARATION_ROLES = {"verify", "verification", "screenshot", "pre_review"}


def _correction_findings(
    root: str,
    spans: list[Span],
    profile: PolicyProfile,
) -> Iterator[Signal]:
    finding = partial(_signal, root, profile)
    bounds = profile.bounded_corrections
    attempts: dict[tuple[ReviewKey | None, str], list[Span]] = defaultdict(list)
    batches: dict[ReviewKey | None, dict[str, Span]] = defaultdict(dict)
    verification: dict[tuple[str, str, str, str], list[Span]] = defaultdict(list)
    for span in spans:
        kind = span.wire.kind
        if kind == "full_verification" or span.metadata.get("fullVerification") is True:
            for item in span.wire.evidence:
                if isinstance(item, VerificationEvidence):
                    rev = item.revision
                    verification[
                        rev.candidate_sha, rev.base_sha, rev.diff_sha256, item.command
                    ].append(span)
        if kind not in {"correction_attempt", "correction_batch"}:
            continue
        review = _review_key(span)
        if kind == "correction_attempt":
            attempts[review, _text(span, "check") or "unspecified"].append(span)
        batch = _text(span, "batchId")
        if batch or kind == "correction_batch":
            batches[review][batch or span.id] = span
        count, file_limit = (
            span.metadata.get("changedFileCount"),
            bounds.max_changed_files,
        )
        if file_limit is not None and type(count) is int and count > file_limit:
            message = (
                f"Correction changed {count} files against a limit of {file_limit}."
            )
            yield finding("correction-scope", message, [span])
        if span.metadata.get("unrequestedTestEdits") is True:
            message = "Correction included unrequested test or fixture changes."
            yield finding("correction-scope", message, [span])
    limit = bounds.max_attempts_per_check
    for (_, check), repeats in attempts.items():
        if len(repeats) > limit:
            message = f"Check {check} had {len(repeats)} correction attempts against a limit of {limit}."
            yield finding("correction-attempt-limit", message, repeats)
    for group in batches.values():
        if len(group) > bounds.max_batches:
            message = f"Review had {len(group)} correction batches against a limit of {bounds.max_batches}."
            yield finding("correction-batch-limit", message, group.values())
    for repeats in verification.values():
        if len(repeats) > 1:
            message = (
                f"Full verification ran {len(repeats)} times on the same revision."
            )
            yield finding("redundant-verification", message, repeats)


def _review_key(span: Span) -> ReviewKey | None:
    if review_id := _text(span, "reviewId"):
        return review_id
    if revision := _revision(span):
        return revision.candidate_sha, revision.base_sha, revision.diff_sha256
    return None


def _review_preparation(
    root: str,
    spans: list[Span],
    snapshot: Snapshot,
    forest: Forest,
    profile: PolicyProfile,
    end_ms: int,
) -> Iterator[Signal]:
    delegates = [
        event
        for parent in forest.members(root)
        for event in forest.delegation_events.get(parent, [])
        if event.role in _PREPARATION_ROLES
    ]
    if not delegates:
        return
    children = {snapshot.threads[event.child].id for event in delegates}
    by_child: dict[str, list[tuple[ReviewKey, Span]]] = defaultdict(list)
    first_seats: dict[ReviewKey, Span] = {}
    seat_names: dict[ReviewKey, set[str]] = defaultdict(set)
    for span in spans:
        seat = (
            _text(span, "seat")
            if span.wire.kind in {"review", "council_seat"}
            else None
        )
        child = span.thread_id in children
        if (seat or child) and (key := _review_key(span)):
            if seat:
                first_seats.setdefault(key, span)
                seat_names[key].add(seat)
            if child:
                by_child[span.thread_id].append((key, span))
    for delegation in delegates:
        role = delegation.role
        assert role is not None
        thread = snapshot.threads[delegation.child]
        started = delegation.started_ms
        if started is None:
            started = thread.summary.started_at_ms
        completed = (
            end_ms if delegation.completed_ms is None else delegation.completed_ms
        )
        preparation: dict[ReviewKey, Span] = {}
        for key, span in by_child[thread.id]:
            if started <= span.wire.started_at_ms <= completed:
                preparation.setdefault(key, span)
        for key, evidence in preparation.items():
            if len(seat_names.get(key, ())) < 2:
                continue
            first = first_seats[key]
            panel_start = first.wire.started_at_ms
            if started >= panel_start or (
                role != "pre_review" and evidence.wire.started_at_ms >= panel_start
            ):
                continue
            rule = (
                "redundant-pre-review"
                if role == "pre_review"
                else "separate-verification"
            )
            message = (
                f"Separate {role.replace('_', ' ')} delegate preceded panel review."
            )
            yield _signal(root, profile, rule, message, [evidence, first])


def inspect_corrections(
    root: str,
    spans: list[Span],
    snapshot: Snapshot,
    forest: Forest,
    settings: Settings,
    end_ms: int,
) -> Iterator[Signal]:
    groups: dict[tuple[str, int], list[Span]] = defaultdict(list)
    for span in spans:
        groups[_profile_key(span, settings.profile)].append(span)
    for key, group in groups.items():
        if profile := settings.profiles.get(key):
            yield from _correction_findings(root, group, profile)
            yield from _review_preparation(
                root, group, snapshot, forest, profile, end_ms
            )
