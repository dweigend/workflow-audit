from typing import Annotated, Literal

from pydantic import Field

from ._wire import Contract, WireInt, WireModel


class _Regime(WireModel):
    regime_id: str
    regime_version: WireInt


class VerdictRegime(_Regime):
    kind: Literal["strictest_verdict"]
    invalidate_on_base_change: bool
    require_revision_binding: bool
    verdict_order: list[str]


class ScoreRegime(_Regime):
    kind: Literal["score_thresholds"]
    clean_min_score: float
    local_fixes_min_score: float
    requires_r2: bool


ReviewRegime = Annotated[VerdictRegime | ScoreRegime, Field(discriminator="kind")]


class BoundedCorrections(WireModel):
    max_batches: WireInt
    max_attempts_per_check: WireInt
    max_changed_files: WireInt | None = None


class HarnessBudget(WireModel):
    harness: str
    max_startup_tokens: WireInt | None = None
    max_context_tokens: WireInt | None = None
    max_tool_schema_tokens: WireInt | None = None
    max_reasoning_tokens: WireInt | None = None
    max_output_tokens: WireInt | None = None


class PolicyProfile(Contract):
    profile_id: str
    profile_version: WireInt
    review_regime: ReviewRegime
    bounded_corrections: BoundedCorrections
    harness_budgets: list[HarnessBudget]
