from collections import defaultdict
from collections.abc import Iterator
from itertools import chain

from workflow_audit_contracts import PolicyProfile, VerificationEvidence

from .config import Settings
from .governance import _profile_key, _revision, _signal, _text
from .telemetry import Signal, Snapshot, Span
from .topology import Forest

type ReviewKey = str | tuple[str, str, str]


def _duplicates(
    root: str,
    spans: list[Span],
    profile: PolicyProfile,
) -> Iterator[Signal]:
    verification: dict[tuple[str, str, str, str], list[Span]] = defaultdict(list)
    for span in spans:
        for item in span.wire.evidence:
            if isinstance(item, VerificationEvidence) and (
                span.metadata.get("fullVerification") is True
                or span.wire.kind == "full_verification"
            ):
                rev = item.revision
                verification[
                    (rev.candidate_sha, rev.base_sha, rev.diff_sha256, item.command)
                ].append(span)
    for repeats in verification.values():
        if len(repeats) > 1:
            yield _signal(
                "redundant-verification",
                root,
                repeats,
                f"Full verification ran {len(repeats)} times on the same revision.",
                profile,
            )


def _bounds(root: str, spans: list[Span], profile: PolicyProfile) -> Iterator[Signal]:
    bounds = profile.bounded_corrections
    attempts: dict[tuple[ReviewKey | None, str], list[Span]] = defaultdict(list)
    batches: dict[ReviewKey | None, dict[str, Span]] = defaultdict(dict)
    for span in spans:
        if span.wire.kind not in {"correction_attempt", "correction_batch"}:
            continue
        review = _review_key(span)
        if span.wire.kind == "correction_attempt":
            attempts[(review, _text(span, "check") or "unspecified")].append(span)
        batch = _text(span, "batchId")
        if batch or span.wire.kind == "correction_batch":
            batches[review][batch or span.id] = span
        count = span.metadata.get("changedFileCount")
        if (
            bounds.max_changed_files is not None
            and type(count) is int
            and count > bounds.max_changed_files
        ):
            yield _signal(
                "correction-scope",
                root,
                [span],
                f"Correction changed {count} files against a limit of {bounds.max_changed_files}.",
                profile,
            )
        if span.metadata.get("unrequestedTestEdits") is True:
            yield _signal(
                "correction-scope",
                root,
                [span],
                "Correction included unrequested test or fixture changes.",
                profile,
            )
    for (_, check), repeats in attempts.items():
        limit = bounds.max_attempts_per_check
        if len(repeats) > limit:
            yield _signal(
                "correction-attempt-limit",
                root,
                repeats,
                f"Check {check} had {len(repeats)} correction attempts against a limit of {limit}.",
                profile,
            )
    for group in batches.values():
        if len(group) > bounds.max_batches:
            yield _signal(
                "correction-batch-limit",
                root,
                list(group.values()),
                f"Review had {len(group)} correction batches against a limit of {bounds.max_batches}.",
                profile,
            )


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
    panels: dict[ReviewKey, list[Span]] = defaultdict(list)
    by_thread: dict[str, list[Span]] = defaultdict(list)
    for span in spans:
        by_thread[span.thread_id].append(span)
        if (
            span.wire.kind in {"review", "council_seat"}
            and _text(span, "seat")
            and (key := _review_key(span))
        ):
            panels[key].append(span)
    panels = {
        key: seats
        for key, seats in panels.items()
        if len({_text(span, "seat") for span in seats}) >= 2
    }
    for delegation in chain.from_iterable(
        forest.delegation_events.get(parent, []) for parent in forest.members(root)
    ):
        role = delegation.role
        if role not in {"verify", "verification", "screenshot", "pre_review"}:
            continue
        thread = snapshot.threads[delegation.child]
        started = delegation.started_ms
        if started is None:
            started = thread.summary.started_at_ms
        completed = (
            end_ms if delegation.completed_ms is None else delegation.completed_ms
        )
        preparation: dict[ReviewKey, Span] = {}
        for span in by_thread[thread.id]:
            if started <= span.wire.started_at_ms <= completed and (
                key := _review_key(span)
            ):
                preparation.setdefault(key, span)
        for key, evidence in preparation.items():
            seats = panels.get(key)
            if not seats or started >= seats[0].wire.started_at_ms:
                continue
            if (
                role != "pre_review"
                and evidence.wire.started_at_ms >= seats[0].wire.started_at_ms
            ):
                continue
            yield _signal(
                "redundant-pre-review"
                if role == "pre_review"
                else "separate-verification",
                root,
                [evidence, seats[0]],
                f"Separate {role.replace('_', ' ')} delegate preceded panel review.",
                profile,
            )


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
            yield from _bounds(root, group, profile)
            yield from _duplicates(root, group, profile)
            yield from _review_preparation(
                root, group, snapshot, forest, profile, end_ms
            )
