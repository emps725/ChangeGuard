"""Offline contract tests: no network, keys or model calls."""

import subprocess
import sys
import time

import pytest
from git import Repo
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from backend import agents
from backend.ai import contracts as c
from backend.ai.state import WorkflowState, initial_state
from tests import ai_fixtures as fx


def inputs():
    report = fx.legacy_report()
    return (
        c.identity_from_legacy(report),
        c.changes_from_legacy(report),
        "+x",
        c.dependency_input_from_legacy(report),
    )


def risk(**over):
    data = dict(
        factors=dict(dependency=25.0, compatibility=90.0, testing_gap=100.0),
        score=66.5,
        level="medium",
        rules_version="test",
    )
    data.update(over)
    return c.RiskResult(**data)


def report(**over):
    identity, _, _, graph = inputs()
    data = dict(identity=identity, status="completed", evidence=graph.evidence)
    data.update(over)
    return c.AnalysisReport(**data)


def finding(**over):
    data = dict(
        component_id="order.py",
        reason="Reads amount.",
        support="conditional",
        evidence_ids=["E1"],
    )
    data.update(over)
    return c.DependencyFinding(**data)


ERROR = c.WorkflowError(kind="timeout", stage="code_analysis", message="Timed out")


@pytest.mark.parametrize(
    "over",
    [
        dict(base_commit="main"),
        dict(target_commit="B" * 40),
        dict(analysis_id=""),
        dict(extra=1),
    ],
)
def test_invalid_identity(over):
    data = dict(
        analysis_id="1", repository_id="r", base_commit=fx.BASE, target_commit=fx.TARGET
    )
    with pytest.raises(ValidationError):
        c.AnalysisIdentity(**{**data, **over})


@pytest.mark.parametrize(
    "over",
    [
        dict(path="/etc/passwd"),
        dict(path="../x.py"),
        dict(path="C:/x.py"),
        dict(path="a\\b.py"),
        dict(start_line=0),
        dict(start_line=2, end_line=1),
        dict(id="evidence-1"),
    ],
)
def test_invalid_evidence(over):
    data = dict(id="E1", commit=fx.BASE, path="a.py", start_line=1, end_line=1)
    with pytest.raises(ValidationError):
        c.EvidenceRef(**{**data, **over})


@pytest.mark.parametrize("value", [-0.1, 100.1, float("nan"), float("inf"), "50", True])
@pytest.mark.parametrize("factor", ["dependency", "compatibility", "testing_gap"])
def test_factor_out_of_range(factor, value):
    data = dict(dependency=0, compatibility=0, testing_gap=0)
    with pytest.raises(ValidationError):
        c.RiskFactors(**{**data, factor: value})


@pytest.mark.parametrize("factor", ["dependency", "compatibility", "testing_gap"])
def test_unknown_factor_stays_unknown(factor):
    factors = dict(dependency=10, compatibility=10, testing_gap=10) | {factor: None}
    result = risk(factors=factors, score=None, level="unknown")
    assert getattr(result.factors, factor) is None and result.score is None
    assert c.RiskResult.model_validate_json(result.model_dump_json()) == result
    for over in [
        dict(score=0, level="unknown"),
        dict(score=None, level="low"),
        dict(score=None, level="unknown", contributions={factor: 0}),
    ]:
        with pytest.raises(ValidationError):
            risk(factors=factors, **over)


def test_factor_cannot_be_omitted_and_known_factors_need_a_score():
    with pytest.raises(ValidationError):
        c.RiskFactors(dependency=1, compatibility=1)
    with pytest.raises(ValidationError):
        risk(score=None, level="unknown")


def test_claims_need_evidence():
    for support in ["supported", "conditional"]:
        with pytest.raises(ValidationError):
            finding(support=support, evidence_ids=[])
    assert finding(support="unresolved", evidence_ids=[]).support == "unresolved"
    assert c.DependencyFinding(component_id="x", reason="y").support == "unresolved"
    with pytest.raises(ValidationError):
        finding(support="confirmed")


def test_unsupported_evidence_identifiers():
    with pytest.raises(ValidationError, match="Unknown evidence IDs"):
        report(findings=[finding(evidence_ids=["E99"])])
    with pytest.raises(ValidationError, match="Unknown evidence IDs"):
        claim = dict(
            component_id="x",
            description="y",
            support="supported",
            evidence_ids=["E99"],
        )
        report(code=dict(summary="s", compatibility="unknown", findings=[claim]))
    broken = fx.legacy_report()
    broken["nodes"][1]["refs"] = ["E99"]
    with pytest.raises(ValidationError, match="Unknown evidence IDs"):
        c.dependency_input_from_legacy(broken)


def test_evidence_must_be_unique_and_from_compared_commits():
    item = inputs()[3].evidence[0]
    with pytest.raises(ValidationError, match="Duplicate evidence"):
        report(evidence=[item, item])
    with pytest.raises(ValidationError, match="outside this analysis"):
        report(evidence=[item.model_copy(update=dict(commit="c" * 40))])


def test_partial_and_failed_states():
    failed_stage = c.AgentExecution(stage="code_analysis", status="failed")
    assert report(status="partial", errors=[ERROR]).errors[0].kind == "timeout"
    assert report(status="partial", limitations=["No test inventory"])
    assert report(status="failed", errors=[ERROR], executions=[failed_stage])
    for over in [
        dict(status="partial"),
        dict(status="failed"),
        dict(status="completed", errors=[ERROR]),
        dict(status="completed", executions=[failed_stage]),
        dict(status="done"),
    ]:
        with pytest.raises(ValidationError):
            report(**over)


def test_assessment_cannot_score_or_add_components():
    with pytest.raises(ValidationError):
        c.RiskAssessment(summary="s", score=1)
    caveat = dict(component_id="invented.py", caveat="x")
    with pytest.raises(ValidationError, match="no finding"):
        report(findings=[finding()], assessment=dict(summary="s", caveats=[caveat]))
    with pytest.raises(ValidationError):
        c.RecommendedTest(kind="existing_discovered", name="t")
    assert c.RecommendedTest(kind="proposed", name="t").test_file is None


def test_usage_totals_keep_unknown_apart_from_zero():
    def run(**kw):
        return c.AgentExecution(stage="code_analysis", status="succeeded", **kw)

    known = run(
        provider="gemini",
        request_attempts=1,
        input_tokens_reported=10,
        output_tokens_reported=2,
        latency_ms=5,
    )
    skipped = run(request_attempts=0)
    assert c.ApiUsage.total((known, known, skipped)).input_tokens_reported == 20
    assert c.ApiUsage.total(()).request_attempts == 0
    mixed = c.ApiUsage.total((known, run(request_attempts=1)))
    assert mixed.request_attempts == 2 and mixed.input_tokens_reported is None
    assert c.ApiUsage.total((run(),)).request_attempts is None
    with pytest.raises(ValidationError):
        run(request_attempts=-1)


def test_existing_agent_schemas_are_compatible():
    stage = c.Stage.DEPENDENCY
    found, error = c.parse_model_response(fx.FINDINGS_RESPONSE, agents.Findings, stage)
    assert error is None
    graph = inputs()[3]
    mapped = c.dependency_findings_from_legacy(
        found.model_dump()["findings"], graph.candidates
    ).findings[0]
    assert mapped.impact == "direct" and mapped.support == "unresolved"

    code = agents.Code.model_validate_json(fx.CODE_RESPONSE).model_dump()
    assert c.CodeAnalysisResult(**code).compatibility == "possible"
    assert agents.Advice.model_validate_json(fx.ADVICE_RESPONSE).proposed_tests
    invented = [dict(file="ghost.py", reason="x", refs=["E1"])]
    ghost = c.dependency_findings_from_legacy(invented, graph.candidates)
    assert ghost.findings[0].impact is None


@pytest.mark.parametrize("raw", fx.MALFORMED_RESPONSES)
def test_malformed_model_response(raw):
    value, error = c.parse_model_response(raw, c.CodeAnalysisResult, c.Stage.CODE)
    assert value is None and error.kind == "malformed_response"
    assert not error.retryable and "cut off" not in error.message


def test_missing_legacy_data_is_not_defaulted():
    for key in ["eligible", "tests", "parse_complete", "evidence"]:
        data = fx.legacy_report()
        del data[key]
        with pytest.raises(KeyError):
            c.dependency_input_from_legacy(data)
    partial_risk = fx.legacy_report()["risk"]
    del partial_risk["testing_gap"]
    with pytest.raises(KeyError):
        c.risk_from_legacy(partial_risk)


def test_serialization_is_deterministic_and_immutable():
    first, second = [c.dependency_input_from_legacy(fx.legacy_report()) for _ in "12"]
    assert first.model_dump_json() == second.model_dump_json()
    assert c.DependencyInput.model_validate_json(first.model_dump_json()) == first
    full = report(
        findings=[finding()],
        risk=c.risk_from_legacy(fx.legacy_report()["risk"]),
    )
    assert c.AnalysisReport.model_validate_json(full.model_dump_json()) == full
    with pytest.raises(ValidationError):
        full.status = "failed"
    assert isinstance(full.findings, tuple)


def test_state_works_with_langgraph_without_leaking_between_runs():
    def node(state: WorkflowState):
        return dict(errors=(ERROR,), limitations=("one",), status="partial")

    builder = StateGraph(WorkflowState)
    builder.add_node("first", node)
    builder.add_node("second", node)
    builder.add_edge(START, "first")
    builder.add_edge("first", "second")
    builder.add_edge("second", END)
    app = builder.compile()
    start = initial_state(*inputs())
    for _ in range(2):
        result = app.invoke(start)
        assert len(result["errors"]) == 2 and result["limitations"] == ("one", "one")
        assert result["identity"] == start["identity"]
    assert start["errors"] == () and start["status"] == "pending"


def test_adapts_a_real_static_report(tmp_path, monkeypatch):
    """Guards against drift between the contracts and the existing worker."""
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")  # main loads .env
    from backend import main

    monkeypatch.setattr(main, "root", tmp_path)
    monkeypatch.setattr(main.diff_service, "workspace_root", tmp_path)
    main.demo.chain(tmp_path)
    with Repo(tmp_path / "servicechain") as repo:
        parent = repo.head.commit.parents[0].hexsha
    for repository, base, target in [
        ("demostore", "baseline", "renamed"),
        ("servicechain", parent, "HEAD"),
    ]:
        request = main.Analysis(
            repository_id=repository, base_commit=base, target_commit=target
        )
        run = dict(id=repository, created=time.time(), **request.model_dump())
        main.worker(request, run)
        assert run["status"] == "completed", run
        identity = c.identity_from_legacy(run)
        graph = c.dependency_input_from_legacy(run)
        assert c.changes_from_legacy(run)
        result = c.risk_from_legacy(run["risk"])
        assert result.score == run["risk"]["score"]
        c.AnalysisReport(
            identity=identity,
            status="completed",
            evidence=graph.evidence,
            risk=result,
        )


def test_import_has_no_provider_side_effects():
    code = (
        "import socket, sys\n"
        "def no(*a, **k): raise AssertionError('network')\n"
        "socket.socket.connect = no\n"
        "import backend.ai.contracts, backend.ai.state\n"
        "assert not {'backend.agents', 'httpx', 'groq'} & set(sys.modules)\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
