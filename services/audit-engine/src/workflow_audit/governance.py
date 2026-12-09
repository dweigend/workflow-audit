from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import cast

from pydantic import BaseModel
from workflow_audit_contracts import (
    CiEvidence,
    CodeInferenceEvidence,
    CouncilSeatNode,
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
    root: str,
    profile: PolicyProfile | tuple[str, int],
    rule: str,
    message: str,
    evidence: Iterable[Span | EvidenceRef],
    *,
    informational: bool = False,
) -> Signal:
    key = (
        (profile.profile_id, profile.profile_version)
        if isinstance(profile, PolicyProfile)
        else profile
    )
    refs = [
        ref
        for item in evidence
        for ref in (item.refs if isinstance(item, Span) else (item,))
    ]
    return Signal(
        rule,
        "governance",
        root,
        message,
        refs,
        "info" if informational else "warning",
        key,
    )


RevisionEvidence = (
    CiEvidence | TargetedProbeEvidence | VerificationEvidence | CodeInferenceEvidence
)
type Regime = VerdictRegime | ScoreRegime

_REVIEW_KINDS = {"review", "council_seat", "review_verdict", "revision", "verification"}
_REVIEW_FIELDS = {"reviewId", "seat", "verdict", "expectedHeadSha"}


def _revision_evidence(span: Span) -> list[RevisionEvidence]:
    return [item for item in span.wire.evidence if isinstance(item, RevisionEvidence)]


def _revision(
    span: Span, evidence: list[RevisionEvidence] | None = None
) -> Revision | None:
    if span.wire.revision is not None:
        return span.wire.revision
    if evidence is None:
        evidence = _revision_evidence(span)
    if evidence and all(item.revision == evidence[0].revision for item in evidence):
        return evidence[0].revision
    return None


@dataclass(frozen=True, slots=True)
class _ReviewSpan:
    span: Span
    evidence: list[RevisionEvidence]
    revision: Revision | None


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


def _bound(
    observed: Revision | None, revision: Revision | None, regime: Regime
) -> bool:
    if not isinstance(regime, VerdictRegime) or not (
        regime.require_revision_binding or regime.invalidate_on_base_change
    ):
        return True
    return (
        observed is not None
        and revision is not None
        and observed.candidate_sha == revision.candidate_sha
        and observed.diff_sha256 == revision.diff_sha256
        and (
            not regime.invalidate_on_base_change
            or observed.base_sha == revision.base_sha
        )
    )


def _seat_verdict(span: Span, regime: Regime) -> str | None:
    if isinstance(regime, VerdictRegime):
        verdict = _text(span, "verdict")
        return verdict if verdict in regime.verdict_order else None
    score = span.metadata.get("score")
    if type(score) not in (int, float):
        return None
    score = cast(int | float, score)
    if score >= regime.clean_min_score:
        if not regime.requires_r2 or span.metadata.get("round") == 2:
            return "CLEAN"
        return None
    return "LOCAL FIXES" if score >= regime.local_fixes_min_score else "STOP"


def _unique_refs(evidence: Iterable[EvidenceRef]) -> list[EvidenceRef]:
    return list(
        {(item.thread_id, item.evidence_id): item for item in evidence}.values()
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
    return _unique_refs(evidence)


def _record_stop(result: Governance, span: Span, profile: PolicyProfile) -> None:
    thread = span.thread_id
    if span.wire.kind == "technical_stop":
        reason = _text(span, "reason") or "Technical prerequisite unavailable"
        stop = TechnicalStop.model_validate(
            {"threadId": thread, "reason": reason, "evidenceRefs": span.refs}
        )
        result.stops.append(stop)
        result.signals.append(
            _signal(thread, profile, "technical-stop", reason, [span])
        )
        return
    question = _text(span, "question")
    decision = _text(span, "userDecision")
    follow_up = _text(span, "followUpTask")
    if question and decision and follow_up:
        interview = ReviewInterviewNode.model_validate(
            {
                "id": f"event:interview:{span.id}",
                "kind": "review_interview",
                "label": "Review interview",
                "threadId": thread,
                "question": question,
                "userDecision": decision,
                "followUpTask": follow_up,
                "evidenceRefs": _decision_refs(span),
            }
        )
        result.interviews.append(interview)
    message = question or "Review stop requires a decision."
    result.signals.append(
        _signal(thread, profile, "decision-stop", message, [span], informational=True)
    )


def _current_revision(facts: list[_ReviewSpan], regime: Regime) -> Revision | None:
    non_ci = ci = None
    for fact in reversed(facts):
        span, revision = fact.span, fact.revision
        if revision is not None:
            if _text(span, "seat") and _seat_verdict(span, regime) is not None:
                return revision
            if non_ci is None and not (
                fact.evidence
                and all(isinstance(item, CiEvidence) for item in fact.evidence)
            ):
                non_ci = revision
        if non_ci is None and ci is None:
            for item in reversed(fact.evidence):
                if isinstance(item, CiEvidence):
                    ci = item.revision
                    break
    return non_ci or ci


def _expected_head(facts: list[_ReviewSpan], revision: Revision | None) -> str | None:
    if revision is None:
        return None
    for fact in reversed(facts):
        if fact.revision == revision and (head := _text(fact.span, "expectedHeadSha")):
            return head
    for fact in reversed(facts):
        for item in reversed(fact.evidence):
            if (
                isinstance(item, CiEvidence)
                and item.revision == revision
                and item.expected_head_sha
                == item.observed_head_sha
                == revision.candidate_sha
            ):
                return item.expected_head_sha
    return None


def _evidence_matches(
    item: RevisionEvidence,
    revision: Revision | None,
    expected: str | None,
    regime: Regime,
) -> bool:
    if not _bound(item.revision, revision, regime):
        return False
    if (
        isinstance(item, CiEvidence)
        and isinstance(regime, VerdictRegime)
        and (regime.require_revision_binding or expected)
    ):
        return expected == item.expected_head_sha == item.observed_head_sha
    return True


def _seat_refs(span: Span, seat: str, regime: Regime) -> Iterator[EvidenceRef]:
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


def _review_model[T: BaseModel](model: type[T], **fields: object) -> T:
    # Optional review fields are absent on the wire when unobserved.
    return model.model_validate(
        {key: value for key, value in fields.items() if value is not None}
    )


def _review(
    root: str,
    facts: list[_ReviewSpan],
    profile: PolicyProfile,
    active_revision: Revision | None,
) -> Governance:
    result = Governance()
    regime = profile.review_regime
    revision = active_revision or _current_revision(facts, regime)
    expected = _expected_head(facts, revision)
    requires_head = (
        isinstance(regime, VerdictRegime) and regime.require_revision_binding
    )

    def warn(
        rule: str, message: str, evidence: Iterable[Span | EvidenceRef] | None = None
    ) -> None:
        if evidence is None:
            evidence = (fact.span for fact in facts)
        result.signals.append(_signal(root, profile, rule, message, evidence))

    if expected and not _GIT_SHA.fullmatch(expected):
        warn("review-head-mismatch", "The review's expected head is not a full SHA.")
        expected = None
    missing_binding = requires_head and expected is None
    if missing_binding:
        warn(
            "review-revision-binding-missing",
            "Review lacks an observed expected head bound to its current revision.",
        )
    references = []
    seat_votes: dict[str, tuple[Span, str]] = {}
    ci: dict[str, tuple[EvidenceRef, CiEvidence]] = {}
    failed_probes: list[EvidenceRef] = []
    pending_r2: dict[str, Span] = {}
    stale: dict[str, Span] = {}
    for fact in facts:
        span = fact.span
        for item in fact.evidence:
            if not _evidence_matches(item, revision, expected, regime):
                stale[span.id] = span
                continue
            reference = ref(span.thread_id, item.id)
            references.append(reference)
            if isinstance(item, CiEvidence):
                ci[item.check] = (reference, item)
            elif isinstance(item, TargetedProbeEvidence) and item.result == "failed":
                failed_probes.append(reference)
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
        if _bound(fact.revision, revision, regime):
            seat_votes[seat] = (span, verdict)
        else:
            stale[span.id] = span
        numeric_score = (
            float(score)
            if isinstance(score, (float, int)) and not isinstance(score, bool)
            else None
        )
        node = _review_model(
            CouncilSeatNode,
            id=f"event:seat:{span.id}",
            kind="council_seat",
            label=f"{seat}: {verdict}",
            seat=seat,
            verdict=verdict,
            profile=profile_ref(profile),
            revision=fact.revision,
            threadId=span.thread_id,
            evidenceRefs=span.refs,
            score=numeric_score,
        )
        result.seats.append(node)
    if stale:
        warn(
            "stale-review-evidence",
            "Review evidence does not bind to the expected head and current candidate/base/diff.",
            stale.values(),
        )
    if expected and revision and expected != revision.candidate_sha:
        warn(
            "review-head-mismatch",
            "The review's expected head differs from its candidate SHA.",
        )
        if requires_head:
            seat_votes.clear()
    if pending_r2:
        warn(
            "review-r2-pending",
            "Review requires a second round before it can record CLEAN.",
            pending_r2.values(),
        )
    if not seat_votes and not references and not missing_binding:
        return result

    order = (
        regime.verdict_order
        if isinstance(regime, VerdictRegime)
        else ["CLEAN", "LOCAL FIXES", "STOP"]
    )
    votes = dict.fromkeys(vote for _, vote in seat_votes.values())
    strictest = max(votes, key=order.index, default=None)
    verdict = (
        None if missing_binding or (strictest == "CLEAN" and pending_r2) else strictest
    )
    recorded = next(
        (
            fact.span
            for fact in reversed(facts)
            if fact.span.wire.kind == "review_verdict"
            and (not requires_head or fact.revision == revision)
        ),
        None,
    )
    if recorded and verdict and _text(recorded, "verdict") not in {None, verdict}:
        warn(
            "review-verdict-mismatch",
            f"Recorded verdict disagrees with the strictest seat verdict ({verdict}).",
            [recorded, *(span for span, _ in seat_votes.values())],
        )
    for seat, (span, _) in seat_votes.items():
        references.extend(_seat_refs(span, seat, regime))
    record = _review_model(
        ReviewRecord,
        profile=profile_ref(profile),
        revision=revision,
        expectedHeadSha=expected,
        verdict=verdict,
        evidenceRefs=_unique_refs(references),
    )
    result.reviews.append(record)
    if len(votes) > 1:
        labels = ", ".join(sorted(votes, key=order.index))
        warn(
            "seat-dissent",
            f"Seat verdicts {labels}; strictest is {strictest}.",
            (span for span, _ in seat_votes.values()),
        )
    if failed_probes:
        green = bool(ci) and all(item.result == "passed" for _, item in ci.values())
        message = "Targeted probe failed."
        if green:
            message = "Targeted probe failed despite green CI."
            failed_probes.extend(reference for reference, _ in ci.values())
        warn("targeted-probe-failed", message, failed_probes)
    return result


def inspect_reviews(root: str, spans: list[Span], settings: Settings) -> Governance:
    result = Governance()
    revisions: dict[str, Revision] = {}
    groups: dict[tuple[tuple[str, int], str], list[_ReviewSpan]] = defaultdict(list)
    for span in spans:
        kind = span.wire.kind
        if kind in {"technical_stop", "review_interview"}:
            _record_stop(result, span, settings.profile)
        evidence = _revision_evidence(span)
        if not evidence and kind not in _REVIEW_KINDS:
            continue
        revision = _revision(span, evidence)
        if (
            not evidence
            and revision is None
            and _REVIEW_FIELDS.isdisjoint(span.metadata)
        ):
            continue
        group = _text(span, "reviewId") or (revision.candidate_sha if revision else "")
        if kind == "revision" and revision is not None:
            revisions[group] = revision
        key = _profile_key(span, settings.profile)
        groups[key, group].append(_ReviewSpan(span, evidence, revision))
    for (profile_key, group), members in groups.items():
        profile = settings.profiles.get(profile_key)
        if profile is None:
            name, version = profile_key
            message = f"Review profile {name} version {version} is unavailable."
            evidence = (fact.span for fact in members)
            result.signals.append(
                _signal(root, profile_key, "unknown-review-profile", message, evidence)
            )
            continue
        result.extend(_review(root, members, profile, revisions.get(group)))
    return result
