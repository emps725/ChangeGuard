"""The explanation and uncertainty fields of the public report."""

import json
import re

import pytest

from backend.ai import contracts as c
from backend.ai import report_view as rv
from backend.ai import risk_agent as ra
from backend.ai import risk_calculator as rc
from backend.ai import service as sv
from backend.ai import workflow as wf
from tests import report_fixtures as rf
from tests import test_ai_workflow as t
from tests import test_consent as tc
from tests import test_evidence_validator as fx
from tests.test_ai_workflow import no_external_network  # noqa: F401  (autouse)
from tests.test_field_claims import run as run_with_claims
from tests.test_field_claims import use

# What a consumer of the first sample reports could rely on.
ORIGINAL = {
    "report": {
        "schema_version", "analysis_id", "repository_id", "base_commit",
        "target_commit", "status", "summary", "risk", "findings", "impacts",
        "recommendations", "tests", "observed_test_results", "evidence",
        "limitations", "messages",
    },
    "risk": {"score", "level", "rules_version", "factors", "unknown_factors"},
    "finding": {"component_id", "impact", "support", "path", "evidence_ids"},
}
ADDED = {
    "report": {"mechanisms", "caveats", "open_questions"},
    "risk": {
        "contributions", "weights", "formula", "basis", "unknown_reasons",
        "evidence_ids",
    },
    "finding": {"reason", "severity", "severity_reason", "observation"},
}


def view(result):
    return rv.public_report(result)


def test_known_factors_and_contributions_add_up():
    result = t.run(t.HIGH)
    risk, source = view(result).risk, result.report.risk
    assert risk.factors.model_dump() == source.factors.model_dump()
    assert risk.contributions.model_dump() == source.contributions.model_dump()
    assert sum(risk.contributions.model_dump().values()) == pytest.approx(risk.score)
    for name, part in risk.contributions.model_dump().items():
        weight = getattr(risk.weights, name)
        assert part == pytest.approx(weight * getattr(risk.factors, name))
    assert risk.formula == "R = 0.40*D + 0.35*C + 0.25*T"
    assert len(risk.basis) == 3 and risk.rules_version == "v1"
    assert risk.unknown_reasons == () and set(risk.evidence_ids) <= {"E1", "E2", "E3"}


def test_partially_known_factors_explain_only_what_is_known():
    result = t.run(t.request(dependencies=t.dependencies(test_count=1)))
    risk = view(result).risk  # only compatibility has no evidence
    assert risk.score is None and risk.level == "unknown"
    assert risk.contributions.compatibility is None
    assert risk.contributions.dependency is not None
    assert [u.factor for u in risk.unknown_reasons] == ["compatibility"]
    assert not any(x.startswith("Compatibility:") for x in risk.basis)
    said = view(result).open_questions
    assert "Unknown compatibility: There is no deterministic compatibility evidence." in said


def test_all_unknown_without_dependency_analysis():
    report = view(t.run(t.request(dependencies=None), ()))
    assert report.risk.contributions == rv.PublicFactors(
        dependency=None, compatibility=None, testing_gap=None
    )
    assert report.risk.basis == () and len(report.risk.unknown_reasons) == 3
    assert report.status == "partial" and report.findings == ()


def test_every_calculator_reason_has_public_wording():
    """Each reason the calculator can write is matched; none is repeated as is."""
    source = open(rc.__file__, encoding="utf-8").read()
    starts = [start for start, _ in rv._REASONS]
    literals = re.findall(r'(?:reasons?\.append\(|reason = |return None, \[)\s*f?"([^"{:]+)', source)
    assert len(literals) >= 10
    for literal in literals:
        assert any(literal.startswith(s) or s.startswith(literal) for s in starts), literal
    for kind in c.ParseFailureKind:
        assert f"{kind.value} in " in starts


def test_free_text_in_a_reason_is_never_published():
    result = t.run()
    risk = result.report.risk.model_copy(
        update=dict(unknown_reasons=("compatibility: SECRET-TOKEN in /srv/x",))
    )
    report = result.report.model_copy(update=dict(risk=risk))
    out = view(result.model_copy(update=dict(report=report)))
    assert "SECRET" not in out.model_dump_json()
    assert out.risk.unknown_reasons[0].reason == rv._UNCLASSIFIED


def test_other_rule_versions_get_no_invented_basis():
    result = t.run(t.HIGH)
    risk = result.report.risk.model_copy(update=dict(rules_version="v9"))
    report = result.report.model_copy(update=dict(risk=risk))
    out = view(result.model_copy(update=dict(report=report))).risk
    assert (out.weights, out.formula, out.basis) == (None, None, ())


def test_findings_carry_a_reason_an_unknown_severity_and_a_prediction_flag():
    out = view(t.run(t.HIGH))
    by_name = {f.component_id: f for f in out.findings}
    assert by_name["payment.py"].observation == "changed_in_diff"
    assert by_name["order.py"].observation == "predicted_not_observed"
    assert "payment.py -> order.py" in by_name["order.py"].reason
    for finding in out.findings:
        assert finding.severity == "unknown" and finding.severity_reason
    assert out.observed_test_results == ()
    assert {x.component_id for x in out.caveats} == {"order.py", "checkout.py"}


def test_a_field_read_is_a_conditional_mechanism():
    out = view(run_with_claims([use()]))
    (item,) = out.mechanisms
    assert (item.kind, item.status) == ("field_read", "conditional")
    assert (item.consumer_path, item.consumer_line) == ("order.py", 3)
    assert item.observed_at_runtime is False and "not verified" in item.uncertainty
    assert item.evidence_ids == ("E3",) and item.line_source == "AI agent"


def test_a_removal_alone_claims_no_break():
    out = view(run_with_claims(removals=[c.FieldRemovalClaim(**{
        k: getattr(use(), k)
        for k in ("provider_path", "function", "field", "removal_evidence_id")
    })]))
    (item,) = out.mechanisms
    assert item.status == "removal_only" and item.consumer_path is None
    assert "no break is claimed" in item.uncertainty


def test_an_unsupported_claim_leaves_no_mechanism():
    out = view(run_with_claims([use(consumer_line=1)]))
    assert out.mechanisms == ()
    assert "consumer_line" not in out.model_dump_json()


@pytest.mark.parametrize(
    "field, forge",
    [
        ("mechanisms", lambda o: (o.mechanisms[0].model_copy(update=dict(consumer_line=2)),)),
        ("mechanisms", lambda o: (*o.mechanisms, o.mechanisms[0].model_copy(update=dict(field="x")))),
    ],
)
def test_an_altered_mechanism_is_withheld(monkeypatch, field, forge):
    real = ra.assess_risk

    def forged(*args, **kwargs):
        out = real(*args, **kwargs)
        if kwargs.get("model") is None:
            return out
        return out.model_copy(update={field: forge(out)})

    monkeypatch.setattr(ra, "assess_risk", forged)
    result = run_with_claims([use()])
    out = view(result)
    assert out.mechanisms == () and out.caveats == () and out.status == "partial"
    assert any(field in e.message for e in result.report.errors)


def test_forged_caveats_and_questions_are_not_repeated():
    result = t.run()
    assessment = result.report.assessment.model_copy(
        update=dict(
            caveats=(c.FindingCaveat(component_id="order.py", caveat="It crashed."),),
            unresolved_questions=("Unknown: ghost.py is down", "x" * 20),
        )
    )
    report = result.report.model_copy(update=dict(assessment=assessment))
    out = view(result.model_copy(update=dict(report=report)))
    text = out.model_dump_json()
    assert out.caveats == () and "crashed" not in text and "ghost" not in text


@pytest.mark.parametrize("name", ["ai_disabled", "ai_consent_denied"])
def test_without_ai_the_explanation_is_still_there(name):
    out = rf.build(name)
    assert out.status == "completed" and out.risk.formula
    assert out.risk.unknown_reasons and out.open_questions
    assert {r.origin for r in out.recommendations} <= {"rule_based"}


def test_consent_denied_publishes_no_agent_mechanism():
    out = view(run_with_claims([use()], consent=tc.Source(None), now=lambda: tc.NOW))
    assert out.mechanisms == ()


def test_partial_and_failed_reports():
    partial = view(t.run(t.HIGH, t.providers(t.Fake(TimeoutError()))[0]))
    assert partial.status == "partial" and partial.risk.formula
    bad = t.request(
        compatibility=[t.compat(t.INCOMPATIBLE, ids=("E9",))],
    )
    failed = view(t.run(bad))
    assert failed.status == "failed"
    assert failed.findings == failed.mechanisms == failed.caveats == ()
    assert failed.risk is None and failed.open_questions == ()


def test_refused_record_has_no_report():
    out = sv.review_record(dict(status="running"))
    assert out.status == "failed" and out.report is None


# --- Compatibility with consumers of the first samples ------------------------


@pytest.mark.parametrize("name", rf.SCENARIOS)
def test_original_fields_remain_and_new_ones_are_optional(name):
    data = json.loads((rf.FOLDER / f"{name}.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "1"
    assert set(data) == ORIGINAL["report"] | ADDED["report"]
    old = {k: v for k, v in data.items() if k in ORIGINAL["report"]}
    if old["risk"]:
        assert set(old["risk"]) == ORIGINAL["risk"] | ADDED["risk"]
        old["risk"] = {k: old["risk"][k] for k in ORIGINAL["risk"]}
    for finding in old["findings"]:
        assert set(finding) == ORIGINAL["finding"] | ADDED["finding"]
    old["findings"] = [
        {k: f[k] for k in ORIGINAL["finding"]} for f in old["findings"]
    ]
    rv.PublicReport.model_validate_json(json.dumps(old))  # a report without them


def test_no_internal_data_reaches_the_new_fields():
    claims = [use(), use(consumer_line=1)]
    text = view(run_with_claims(claims)).model_dump_json()
    for word in ("CANARY", "rejected_", "prompt", "api_key", "snippet", "tokens"):
        assert word not in text
    assert not any(e["snippet"] in text for e in fx.EVIDENCE)
