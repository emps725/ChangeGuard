"""Offline tests for the public report: allowlist, provenance and safety."""

import json

import httpx
import pytest

from backend.ai import report_view as rv
from backend.ai import risk_agent as ra
from backend.ai.legacy_input import Notice
from tests import test_ai_workflow as t
from tests.test_ai_workflow import no_external_network  # noqa: F401  (autouse)

MARK = "LEAKMARKER"
FIELDS = {
    "schema_version", "analysis_id", "repository_id", "base_commit",
    "target_commit", "status", "summary", "risk", "findings", "impacts",
    "recommendations", "tests", "observed_test_results", "evidence",
    "limitations", "messages", "mechanisms", "caveats", "open_questions",
}


def view(result, notices=()):
    return rv.public_report(result, notices)


def text(report):
    return report.model_dump_json()


def test_normal_report_has_only_the_allowlisted_fields():
    result = t.run()
    public = view(result)
    assert set(json.loads(text(public))) == FIELDS
    assert public.status == "completed" and public.messages == ()
    assert public.risk.score == result.report.risk.score
    assert public.risk.level == result.report.risk.level
    assert public.impacts == result.impacts
    assert {f.component_id for f in public.findings} == t.names(result)
    assert set(rv.PublicEvidence.model_fields) == {
        "evidence_id", "path", "line", "commit_side", "provenance"
    }


def test_model_prose_snippets_and_usage_are_absent():
    result = t.run()
    public = text(view(result))
    assert "CANARY" not in public
    for item in result.report.evidence:
        assert item.snippet not in public
    for word in ("gemini", "g-model", "tokens", "latency", "rejected", "prompt"):
        assert word not in public.lower()
    assert result.usage.request_attempts == 3 and result.calls  # kept internally


def test_rejected_claims_and_evidence_never_appear():
    class Liar(t.Agent):
        def __call__(self, context, model):
            return self.schema(
                summary=MARK,
                compatibility="possible",
                findings=[
                    dict(
                        component_id=f"{MARK}.py",
                        description=MARK,
                        evidence_ids=["E1"],
                    )
                ],
            )

    result = t.run(code_agent=Liar("CODE", t.c.CodeAnalysisResult))
    assert MARK in result.model_dump_json()  # retained for audit
    assert result.rejected_claims
    assert MARK not in text(view(result))


def test_free_text_from_upstream_is_never_copied():
    secret = f"api_key={MARK} from C:/Users/x/.env"
    result = t.run()
    report = result.report
    risk = report.risk.model_copy(
        update=dict(limitations=(secret,), warnings=(secret,), unknown_reasons=(secret,))
    )
    dirty = result.model_copy(
        update=dict(
            evidence_notes=result.evidence_notes,
            rejected_choices=(secret,),
            report=report.model_copy(update=dict(risk=risk, limitations=(secret,))),
        )
    )
    assert MARK not in text(view(dirty))


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError(f"Authorization: Bearer {MARK}"),
        ra.ModelError(t.c.ErrorKind.AUTH),
        httpx.ReadTimeout(f"{MARK} https://x?key={MARK}"),
    ],
)
def test_provider_failures_stay_private_and_partial(failure):
    pair, log = t.providers(t.Fake(failure, failure, failure))
    result = t.run(pair=pair)
    public = view(result)
    assert "groq" not in log
    assert public.status == "partial" and public.messages
    assert MARK not in result.model_dump_json()
    assert public.risk.score == t.run().report.risk.score


def test_provenance_is_explicit_and_aligned():
    result = t.run()
    public = view(result)
    by_origin = {r.origin for r in public.recommendations}
    assert by_origin == {ra.Origin.MODEL_ASSISTED}
    assert [r.text for r in public.recommendations] == list(
        result.report.assessment.preventive_actions
    )
    assert {x.origin for x in public.tests} == {ra.Origin.MODEL_ASSISTED}


def test_rule_based_when_no_model_runs():
    public = view(t.run(pair=()))
    assert public.recommendations and public.tests
    assert {r.origin for r in public.recommendations} == {ra.Origin.RULE_BASED}
    assert {x.origin for x in public.tests} == {ra.Origin.RULE_BASED}


def test_existing_tests_are_labelled_discovered():
    req = t.request(dependencies=t.dependencies(linked_tests=["test_pay.py"]))
    public = view(t.run(req, ()))
    found = [x for x in public.tests if x.kind == "existing_discovered"]
    assert [x.origin for x in found] == [ra.Origin.DISCOVERED]


def test_origin_does_not_depend_on_the_text_prefix():
    result = t.run()
    flipped = result.model_copy(
        update=dict(
            action_origins=(ra.Origin.RULE_BASED,) * len(result.action_origins)
        )
    )
    assert {r.origin for r in view(flipped).recommendations} == {ra.Origin.RULE_BASED}


def test_unknown_score_is_null_and_named():
    public = view(t.run(t.request(dependencies=None), ()), [Notice.OVERSIZED])
    assert public.status == "partial" and public.findings == ()
    assert public.risk is None or (
        public.risk.score is None and public.risk.unknown_factors
    )
    assert any("analysis limit" in x for x in public.limitations)
    assert any("does not show the change is safe" in x for x in public.limitations)


def test_failed_run_publishes_no_findings():
    req = t.request(changes=[])
    result = t.run(req, ())
    public = view(result)
    assert public.status == "failed" and public.messages
    assert public.findings == () and public.recommendations == ()


def test_score_mismatch_is_stated_without_changing_the_score():
    result = t.run(t.HIGH)
    marked = result.model_copy(
        update=dict(
            rejected_evidence=(
                t.wf.RejectedEvidence(
                    reference=t.fx.EVIDENCE[0], verdict="rejected", codes=()
                ),
            )
        )
    )
    public = view(marked)
    assert any("score still counts them" in x for x in public.limitations)
    assert public.risk.score == result.report.risk.score
    assert t.fx.EVIDENCE[0]["snippet"] not in text(public)


def test_mismatch_wording_does_not_mention_a_score_that_is_unknown():
    result = t.run(t.request(), ())
    assert result.report.risk.score is None
    marked = result.model_copy(
        update=dict(
            rejected_evidence=(
                t.wf.RejectedEvidence(
                    reference=t.fx.EVIDENCE[0], verdict="rejected", codes=()
                ),
            )
        )
    )
    said = " ".join(view(marked).limitations)
    assert "failed validation" in said and "score still counts" not in said
