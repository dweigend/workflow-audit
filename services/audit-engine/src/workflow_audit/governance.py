from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field

from workflow_audit_contracts import (
    CiEvidence,
    CodeInferenceEvidence,
    CouncilSeatNode,
    Evidence,
    EvidenceRef,
    PolicyProfile,
    ReviewInterviewNode,
    ReviewRecord,
    Revision,
    ScoreRegime,
    TargetedProbeEvidence,
    TechnicalStop,
    TraceEvidence,
    VerdictRegime,
    VerificationEvidence,
)

from .config import Settings, profile_ref
from .telemetry import Signal, Span, ref, trace_metadata

_GIT_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass
class Governance:
    signals: list[Signal] = field(default_factory=list)
    reviews: list[ReviewRecord] = field(default_factory=list)
    seats: list[CouncilSeatNode] = field(default_factory=list)
    interviews: list[ReviewInterviewNode] = field(default_factory=list)
    stops: list[TechnicalStop] = field(default_factory=list)

    def extend(self, other: Governance) -> None:
        self.signals.extend(other.signals)
        self.reviews.extend(other.reviews)
        self.seats.extend(other.seats)
        self.interviews.extend(other.interviews)
        self.stops.extend(other.stops)


def _text(span: Span, key: str) -> str | None:
    value = span.metadata.get(key)
    return value if isinstance(value, str) and value else None


def _signal(
    rule: str,
    root: str,
    spans: list[Span],
    message: str,
    profile: PolicyProfile,
    *,
    informational: bool = False,
) -> Signal:
    return Signal(
        rule,
        "governance",
        root,
        message,
        [ref for span in spans for ref in span.refs],
        "info" if informational else "warning",
        (profile.profile_id, profile.profile_version),
    )


_REVISION_EVIDENCE = (
    CiEvidence,
    TargetedProbeEvidence,
    VerificationEvidence,
    CodeInferenceEvidence,
)


def _revision(span: Span) -> Revision | None:
    if span.wire.revision is not None:
        return span.wire.revision
    revisions = [
        item.revision
        for item in span.wire.evidence
        if isinstance(item, _REVISION_EVIDENCE)
    ]
    if revisions and all(item == revisions[0] for item in revisions):
        return revisions[0]
    return None


def _profile_key(span: Span, active: PolicyProfile) -> tuple[str, int]:
    recorded = span.metadata.get("profile")
    if isinstance(recorded, dict):
        profile_id, version = recorded.get("profileId"), recorded.get("profileVersion")
        if (
            isinstance(profile_id, str)
            and profile_id
            and type(version) is int
            and 1 <= version <= 2**53 - 1
        ):
            return profile_id, version
    return active.profile_id, active.profile_version


def _review_scope(
    spans: list[Span],
    active: PolicyProfile,
) -> dict[tuple[tuple[str, int], str], list[Span]]:
    groups = defaultdict(list)
    for span in spans:
        has_evidence = any(
            isinstance(item, _REVISION_EVIDENCE) for item in span.wire.evidence
        )
        if not has_evidence and span.wire.kind not in {
            "review",
            "council_seat",
            "review_verdict",
            "revision",
            "verification",
        }:
            continue
        revision = _revision(span)
        if (
            not has_evidence
            and revision is None
            and not any(
                key in span.metadata
                for key in ("reviewId", "seat", "verdict", "expectedHeadSha")
            )
        ):
            continue
        group_id = _text(span, "reviewId") or (
            revision.candidate_sha if revision else ""
        )
        groups[(_profile_key(span, active), group_id)].append(span)
    return groups


def _bound(
    item: Evidence | Revision | None, revision: Revision, regime: VerdictRegime
) -> bool:
    if isinstance(item, _REVISION_EVIDENCE):
        observed = item.revision
    elif isinstance(item, Revision):
        observed = item
    else:
        return False
    return (
        observed.candidate_sha == revision.candidate_sha
        and observed.diff_sha256 == revision.diff_sha256
        and (
            not regime.invalidate_on_base_change
            or observed.base_sha == revision.base_sha
        )
    )


def _seat_verdict(span: Span, regime: VerdictRegime | ScoreRegime) -> str | None:
    if isinstance(regime, VerdictRegime):
        verdict = _text(span, "verdict")
        return verdict if verdict in regime.verdict_order else None
    score = span.metadata.get("score")
    if type(score) not in (int, float):
        return None
    if isinstance(score, (int, float)) and score >= regime.clean_min_score:
        if not regime.requires_r2 or span.metadata.get("round") == 2:
            return "CLEAN"
        return None
    return (
        "LOCAL FIXES"
        if isinstance(score, (int, float)) and score >= regime.local_fixes_min_score
        else "STOP"
    )


def _decision_refs(span: Span) -> list[EvidenceRef]:
    evidence = list(span.refs)
    extras = span.metadata.get("evidenceRefs")
    if isinstance(extras, list):
        for item in extras:
            if not isinstance(item, dict):
                continue
            thread_id, evidence_id = item.get("threadId"), item.get("evidenceId")
            if (
                isinstance(thread_id, str)
                and thread_id
                and isinstance(evidence_id, str)
                and evidence_id
            ):
                evidence.append(ref(thread_id, evidence_id))
    return list(
        {(item.thread_id, item.evidence_id): item for item in evidence}.values()
    )


def _stop_records(spans: list[Span], active: PolicyProfile) -> Governance:
    result = Governance()
    for span in spans:
        if span.wire.kind == "technical_stop":
            reason = _text(span, "reason") or "Technical prerequisite unavailable"
            result.stops.append(
                TechnicalStop.model_validate(
                    {
                        "threadId": span.thread_id,
                        "reason": reason,
                        "evidenceRefs": span.refs,
                    }
                )
            )
            result.signals.append(
                _signal("technical-stop", span.thread_id, [span], reason, active)
            )
        if span.wire.kind == "review_interview":
            question = _text(span, "question")
            decision = _text(span, "userDecision")
            follow_up = _text(span, "followUpTask")
            if question and decision and follow_up:
                result.interviews.append(
                    ReviewInterviewNode.model_validate(
                        {
                            "id": f"event:interview:{span.id}",
                            "kind": "review_interview",
                            "label": "Review interview",
                            "threadId": span.thread_id,
                            "question": question,
                            "userDecision": decision,
                            "followUpTask": follow_up,
                            "evidenceRefs": _decision_refs(span),
                        }
                    )
                )
            message = question or "Review stop requires a decision."
            result.signals.append(
                _signal(
                    "decision-stop",
                    span.thread_id,
                    [span],
                    message,
                    active,
                    informational=True,
                )
            )
    return result


def _review_evidence(
    span: Span,
    revision: Revision | None,
    expected: str | None,
    regime: VerdictRegime | ScoreRegime,
) -> Iterator[tuple[Evidence, bool]]:
    for item in span.wire.evidence:
        if not isinstance(item, _REVISION_EVIDENCE):
            continue
        matches = True
        if isinstance(regime, VerdictRegime):
            requires_binding = (
                regime.require_revision_binding or regime.invalidate_on_base_change
            )
            matches = not requires_binding or (
                revision is not None and _bound(item, revision, regime)
            )
            if isinstance(item, CiEvidence) and (
                regime.require_revision_binding or expected
            ):
                matches = (
                    matches
                    and expected == item.expected_head_sha == item.observed_head_sha
                )
        yield item, matches


def _expected_head(spans: list[Span], revision: Revision | None) -> str | None:
    explicit = next(
        (
            head
            for span in reversed(spans)
            if revision is not None
            and _revision(span) == revision
            and (head := _text(span, "expectedHeadSha"))
        ),
        None,
    )
    return explicit or next(
        (
            item.expected_head_sha
            for span in reversed(spans)
            for item in reversed(span.wire.evidence)
            if isinstance(item, CiEvidence)
            and revision is not None
            and item.revision == revision
            and item.expected_head_sha
            == item.observed_head_sha
            == revision.candidate_sha
        ),
        None,
    )


def _seat_refs(
    span: Span, seat: str, regime: VerdictRegime | ScoreRegime
) -> Iterator[EvidenceRef]:
    field = "score" if isinstance(regime, ScoreRegime) else "verdict"
    for item in span.wire.evidence:
        if isinstance(item, TraceEvidence):
            detail = trace_metadata(item)
            if (
                detail.get("seat", seat) == seat
                and (detail.get("seat") == seat or field in detail)
                and detail.get(field, span.metadata[field]) == span.metadata[field]
            ):
                yield ref(span.thread_id, item.id)


def _non_ci_revision(span: Span) -> Revision | None:
    evidence = [
        item for item in span.wire.evidence if isinstance(item, _REVISION_EVIDENCE)
    ]
    if evidence and all(isinstance(item, CiEvidence) for item in evidence):
        return None
    return _revision(span)


def _review(
    root: str,
    spans: list[Span],
    profile: PolicyProfile,
    active_revision: Revision | None,
) -> Governance:
    result = Governance()
    regime = profile.review_regime
    revision = active_revision or next(
        (
            rev
            for span in reversed(spans)
            if _text(span, "seat")
            and _seat_verdict(span, regime) is not None
            and (rev := _revision(span))
        ),
        None,
    )
    if revision is None:
        revision = next(
            (rev for span in reversed(spans) if (rev := _non_ci_revision(span))),
            None,
        )
    if revision is None:
        revision = next(
            (
                item.revision
                for span in reversed(spans)
                for item in reversed(span.wire.evidence)
                if isinstance(item, CiEvidence)
            ),
            None,
        )
    expected = _expected_head(spans, revision)
    requires_head = (
        isinstance(regime, VerdictRegime) and regime.require_revision_binding
    )
    if expected and not _GIT_SHA.fullmatch(expected):
        result.signals.append(
            _signal(
                "review-head-mismatch",
                root,
                spans,
                "The review's expected head is not a full SHA.",
                profile,
            )
        )
        expected = None
    missing_binding = requires_head and expected is None
    if missing_binding:
        result.signals.append(
            _signal(
                "review-revision-binding-missing",
                root,
                spans,
                "Review lacks an observed expected head bound to its current revision.",
                profile,
            )
        )
    references = []
    seat_votes: dict[str, tuple[Span, str]] = {}
    ci: dict[str, tuple[Span, CiEvidence]] = {}
    failed_probes: list[tuple[Span, TargetedProbeEvidence]] = []
    pending_r2: dict[str, Span] = {}
    stale: dict[str, Span] = {}
    for span in spans:
        for item, matches in _review_evidence(span, revision, expected, regime):
            if not matches:
                stale[span.id] = span
                continue
            references.append(ref(span.thread_id, item.id))
            if isinstance(item, CiEvidence):
                ci[item.check] = (span, item)
            elif isinstance(item, TargetedProbeEvidence) and item.result == "failed":
                failed_probes.append((span, item))
        seat = _text(span, "seat")
        if not seat:
            continue
        verdict = _seat_verdict(span, regime)
        score = span.metadata.get("score")
        if verdict is None:
            if (
                isinstance(regime, ScoreRegime)
                and regime.requires_r2
                and isinstance(score, (int, float))
                and score >= regime.clean_min_score
                and seat not in seat_votes
            ):
                pending_r2[seat] = span
            continue
        if span.metadata.get("round") == 2:
            pending_r2.pop(seat, None)
        observed = _revision(span)
        bound_seat = True
        if isinstance(regime, VerdictRegime) and (
            regime.require_revision_binding or regime.invalidate_on_base_change
        ):
            bound_seat = revision is not None and _bound(observed, revision, regime)
        if bound_seat:
            seat_votes[seat] = (span, verdict)
        else:
            stale[span.id] = span
        data = {
            "id": f"event:seat:{span.id}",
            "kind": "council_seat",
            "label": f"{seat}: {verdict}",
            "seat": seat,
            "verdict": verdict,
            "profile": profile_ref(profile),
            "revision": observed,
            "threadId": span.thread_id,
            "evidenceRefs": span.refs,
            "score": float(score)
            if isinstance(score, (float, int)) and not isinstance(score, bool)
            else None,
        }
        result.seats.append(
            CouncilSeatNode.model_validate(
                {key: value for key, value in data.items() if value is not None}
            )
        )
    if stale:
        result.signals.append(
            _signal(
                "stale-review-evidence",
                root,
                list(stale.values()),
                "Review evidence does not bind to the expected head and current candidate/base/diff.",
                profile,
            )
        )
    if expected and revision and expected != revision.candidate_sha:
        result.signals.append(
            _signal(
                "review-head-mismatch",
                root,
                spans,
                "The review's expected head differs from its candidate SHA.",
                profile,
            )
        )
        if isinstance(regime, VerdictRegime) and regime.require_revision_binding:
            seat_votes.clear()
    if pending_r2:
        result.signals.append(
            _signal(
                "review-r2-pending",
                root,
                list(pending_r2.values()),
                "Review requires a second round before it can record CLEAN.",
                profile,
            )
        )
    if not seat_votes and not references and not missing_binding:
        return result

    order = (
        regime.verdict_order
        if isinstance(regime, VerdictRegime)
        else ["CLEAN", "LOCAL FIXES", "STOP"]
    )
    votes = [vote for _, vote in seat_votes.values()]
    strictest = max(votes, key=order.index, default=None)
    verdict = (
        None if missing_binding or (strictest == "CLEAN" and pending_r2) else strictest
    )
    recorded = next(
        (
            span
            for span in reversed(spans)
            if span.wire.kind == "review_verdict"
            and (not requires_head or _revision(span) == revision)
        ),
        None,
    )
    if recorded and verdict and _text(recorded, "verdict") not in {None, verdict}:
        result.signals.append(
            _signal(
                "review-verdict-mismatch",
                root,
                [recorded, *(span for span, _ in seat_votes.values())],
                f"Recorded verdict disagrees with the strictest seat verdict ({verdict}).",
                profile,
            )
        )
    for seat, (span, _) in seat_votes.items():
        references.extend(_seat_refs(span, seat, regime))
    record = {
        "profile": profile_ref(profile),
        "revision": revision,
        "expectedHeadSha": expected,
        "verdict": verdict,
        "evidenceRefs": list(
            {(item.thread_id, item.evidence_id): item for item in references}.values()
        ),
    }
    result.reviews.append(
        ReviewRecord.model_validate(
            {key: value for key, value in record.items() if value is not None}
        )
    )
    if len(set(votes)) > 1:
        result.signals.append(
            _signal(
                "seat-dissent",
                root,
                [span for span, _ in seat_votes.values()],
                f"Seat verdicts {', '.join(sorted(set(votes), key=order.index))}; strictest is {strictest}.",
                profile,
            )
        )
    if failed_probes:
        green = bool(ci) and all(item.result == "passed" for _, item in ci.values())
        evidence = failed_probes + (list(ci.values()) if green else [])
        result.signals.append(
            Signal(
                "targeted-probe-failed",
                "governance",
                root,
                "Targeted probe failed despite green CI."
                if green
                else "Targeted probe failed.",
                [ref(span.thread_id, item.id) for span, item in evidence],
                profile_key=(profile.profile_id, profile.profile_version),
            )
        )
    return result


def inspect_reviews(root: str, spans: list[Span], settings: Settings) -> Governance:
    result = _stop_records(spans, settings.profile)
    revisions: dict[str, Revision] = {}
    for span in spans:
        if span.wire.kind == "revision" and (revision := _revision(span)):
            revisions[_text(span, "reviewId") or revision.candidate_sha] = revision
    for (profile_key, group), members in _review_scope(spans, settings.profile).items():
        profile = settings.profiles.get(profile_key)
        if profile is None:
            result.signals.append(
                Signal(
                    "unknown-review-profile",
                    "governance",
                    root,
                    f"Review profile {profile_key[0]} version {profile_key[1]} is unavailable.",
                    [ref for span in members for ref in span.refs],
                    profile_key=profile_key,
                )
            )
            continue
        result.extend(_review(root, members, profile, revisions.get(group)))
    return result
