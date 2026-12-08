import json
from pathlib import Path

import pytest
from jsonschema.exceptions import ValidationError
from pydantic import ValidationError as ModelValidationError
from workflow_audit_contracts import (
    AuditFinding,
    Contract,
    EvalCase,
    GraphIR,
    NormalizedSpan,
    OrchestrationTree,
    PolicyProfile,
    ReviewRecord,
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
                assert _MODELS[name].model_validate(value).to_wire() == value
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

    invalid["evidence"][0]["expectedHeadSha"] = "short"
    with pytest.raises(ModelValidationError, match="expectedHeadSha"):
        NormalizedSpan.model_validate(invalid)
    tree = orchestration["OrchestrationTree"][0]
    with pytest.raises(ModelValidationError, match="expectedHeadSha"):
        ReviewRecord.model_validate({**tree["reviews"][0], "expectedHeadSha": "short"})

    graph = tree["graph"]
    with pytest.raises(ModelValidationError, match="schemaVersion"):
        GraphIR.model_validate({**graph, "schemaVersion": True})
    snake_wire = {"schema_version": 1, "nodes": graph["nodes"], "edges": graph["edges"]}
    with pytest.raises(ModelValidationError):
        GraphIR.model_validate(snake_wire)
    historical_nodes = [
        {k: v for k, v in node.items() if k != "revision"}
        if node["kind"] == "council_seat"
        else node
        for node in graph["nodes"]
    ]
    assert GraphIR.from_wire({**graph, "nodes": historical_nodes}).nodes
    single_graph = json.loads(
        (_FIXTURES / "single-thread.json").read_text(encoding="utf-8")
    )["GraphIR"][0]
    bad_cluster = {
        **single_graph,
        "nodes": [
            {**n, "memberIds": ["unknown"]} if n["kind"] == "loop_cluster" else n
            for n in single_graph["nodes"]
        ],
    }
    duplicate = {**graph, "nodes": [*graph["nodes"], graph["nodes"][0]]}
    dangling = {
        **graph,
        "edges": [*graph["edges"], {"from": "01-parent", "to": "unknown"}],
    }
    for candidate, message in [
        (duplicate, "Duplicate graph node"),
        (dangling, "unknown node"),
        (bad_cluster, "Loop cluster"),
    ]:
        with pytest.raises(ValidationError, match=message):
            GraphIR.from_wire(candidate)
        with pytest.raises(ModelValidationError, match=message):
            GraphIR.model_validate(candidate)

    for child in (tree["rootThreadId"], "unknown", "example-seat-a"):
        link = {"parentThreadId": "example-builder", "childThreadId": child}
        candidate = {**tree, "delegations": [*tree["delegations"], link]}
        with pytest.raises(ValidationError, match="Delegation"):
            OrchestrationTree.from_wire(candidate)
        with pytest.raises(ModelValidationError, match="Delegation"):
            OrchestrationTree.model_validate(candidate)
