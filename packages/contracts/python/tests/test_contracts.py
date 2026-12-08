import json
from pathlib import Path

import pytest
from jsonschema.exceptions import ValidationError
from workflow_audit_contracts import (
    AuditFinding,
    Contract,
    EvalCase,
    GraphIR,
    NormalizedSpan,
    OrchestrationTree,
    PolicyProfile,
    SkillArtifactManifest,
    SkillDiffCandidate,
    SkillUsageSignal,
    ThreadSummary,
)

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
_MODELS: dict[str, type[Contract]] = {
    cls.__name__: cls
    for cls in (
        AuditFinding,
        EvalCase,
        GraphIR,
        NormalizedSpan,
        OrchestrationTree,
        PolicyProfile,
        SkillArtifactManifest,
        SkillDiffCandidate,
        SkillUsageSignal,
        ThreadSummary,
    )
}


def test_shared_fixtures_round_trip_and_ci_requires_expected_head() -> None:
    seen: set[str] = set()
    for path in sorted(_FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        for name, examples in fixture.items():
            for value in examples:
                assert _MODELS[name].from_wire(value).to_wire() == value
                seen.add(name)

    assert seen == _MODELS.keys()
    orchestration = json.loads(
        (_FIXTURES / "orchestration.json").read_text(encoding="utf-8")
    )
    invalid = orchestration["NormalizedSpan"][0]
    del invalid["evidence"][0]["expectedHeadSha"]
    with pytest.raises(ValidationError) as error:
        NormalizedSpan.from_wire(invalid)
    assert list(error.value.absolute_path) == ["evidence", 0]
    assert any("expectedHeadSha" in failure.message for failure in error.value.context)
