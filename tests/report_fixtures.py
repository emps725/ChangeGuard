"""Sample public reports for Member 4. Regenerate with:

    python -m tests.report_fixtures

Every report is produced by the real workflow and ``public_report``. The inputs
are synthetic: no repository, user code, model or test run is behind them. The
fake providers reply with marked text that must never appear in a sample.
"""

import json
from pathlib import Path

from backend import agents
from backend.ai import contracts as c
from backend.ai import report_view as rv
from backend.ai import service as sv
from backend.ai import workflow as wf
from backend.ai.legacy_input import Notice
from tests import test_ai_workflow as t
from tests import test_consent as tc
from tests import test_evidence_validator as fx

FOLDER = Path(__file__).parent / "fixtures" / "public_reports"


def _request(name, base=None, **over):
    base = base or t.request(**over)
    identity = base.identity.model_copy(
        update=dict(
            analysis_id=f"sample-{name}", repository_id="sample-repository"
        )
    )
    return base.model_copy(update=dict(identity=identity))


def _static(request, *notices, reader=None):
    result = wf.run_workflow(
        request, reader=reader or fx.Snapshots(), clock=lambda: 0.0
    )
    return rv.public_report(result, (Notice.AI_DISABLED, *notices))


class _Denied:
    def current(self, identity):
        return None


def _with_ai(request, gemini=None):
    pair, _ = t.providers(gemini)
    return rv.public_report(t.run(request, pair))


def low_risk():
    request = _request(
        "low",
        compatibility=[t.compat("demonstrated_compatible")],
        dependencies=t.dependencies(test_count=1, linked_tests=["test_pay.py"]),
        coverage=c.TestCoverage(
            complete=True,
            components=[
                c.ComponentTests(component_id=name, test_files=["test_pay.py"])
                for name in ("payment.py", "order.py", "checkout.py")
            ],
        ),
    )
    return _static(request)


def high_risk():
    return _static(_request("high", t.HIGH))


def unknown_score():
    return _static(_request("unknown"))


def missing_evidence():
    # One cited line no longer matches the source, so it cannot support anything.
    changed = fx.Snapshots({"checkout.py": "x = 1\n"})
    return _static(_request("missing-evidence"), reader=changed)


def model_assisted():
    return _with_ai(_request("model-assisted", t.HIGH))


def provider_failure():
    failure = t.Fake(RuntimeError("CANARY-SECRET api_key=abc"))
    return _with_ai(_request("provider-failure", t.HIGH), failure)


def _adapter(name, record_changes=None, **ai):
    """Through ``review_record``, so its status and notices are the real ones."""
    record = tc.record(
        id=f"sample-{name}",
        repository_id="sample-repository",
        **(record_changes or {}),
    )
    return sv.review_record(record, tc.Reader(), **ai).report


def ai_disabled():
    return _adapter("ai-disabled")


def consent_denied():
    pair, _ = t.providers()
    return _adapter(
        "consent-denied",
        consent=_Denied(),
        providers=pair,
        code_agent=t.code_agent(),
        dependency_agent=t.deps_agent(),
    )


def oversized_repository():
    # The shape the worker stores when the repository is over its limit.
    empty = dict(nodes=[], edges=[], changed=[], evidence=[], eligible=0)
    return _adapter("oversized", dict(status="partial", diff_only=True, **empty))


def truncated_diff():
    return _adapter("truncated", dict(limitations=["Diff truncated."]))


def verified_field_use():
    claim = dict(
        provider_path="payment.py",
        function="pay",
        field="amount",
        removal_evidence_id="E3",
        consumer_path="order.py",
        consumer_line=3,
    )
    supplied = dict(claim=claim, line_source="manual review")
    return _static(_request("field-use", t.scored(
        "conditional_incompatibility"
    ).model_copy(update=dict(field_claims=(wf.SuppliedFieldUse(**supplied),)))))


def b007_score_discrepancy():
    conditional = t.scored("conditional_incompatibility")
    return _static(_request("b007", conditional))


SCENARIOS = {
    "completed_low_risk": (low_risk, "Low risk; an existing test was discovered."),
    "completed_high_risk": (high_risk, "High risk, rule-based suggestions."),
    "completed_model_assisted": (model_assisted, "Model-assisted suggestions."),
    "unknown_score": (unknown_score, "Score is null: factors are unknown."),
    "partial_missing_evidence": (missing_evidence, "Evidence failed verification."),
    "partial_provider_failure": (provider_failure, "Provider failed; rule-based."),
    "ai_disabled": (ai_disabled, "AI turned off."),
    "ai_consent_denied": (consent_denied, "No consent to use a model."),
    "oversized_repository": (oversized_repository, "Over the analysis limit."),
    "truncated_diff": (truncated_diff, "The diff was truncated."),
    "verified_field_use": (verified_field_use, "A checked field read; conditional."),
    "b007_score_discrepancy": (
        b007_score_discrepancy,
        "UNRESOLVED (B-007): the existing app scores the same inputs differently.",
    ),
}
def build(name):
    return SCENARIOS[name][0]()


def index():
    entries = {name: dict(description=text) for name, (_, text) in SCENARIOS.items()}
    factors = build("b007_score_discrepancy").risk
    legacy = agents.score(
        factors.factors.dependency, 90, factors.factors.testing_gap
    )
    entries["b007_score_discrepancy"].update(
        unresolved_issue="B-007",
        review_score=factors.score,
        existing_app_score=legacy["score"],
        note="Not part of the report schema. Neither score is calibrated.",
    )
    return entries


def render():
    """File name to exact text."""
    files = {
        f"{name}.json": build(name).model_dump(mode="json") for name in SCENARIOS
    }
    files["index.json"] = index()
    files["schema.json"] = rv.PublicReport.model_json_schema(mode="serialization")
    return {
        name: json.dumps(data, indent=2, sort_keys=True) + "\n"
        for name, data in files.items()
    }


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, text in render().items():
        (FOLDER / name).write_text(text, encoding="utf-8", newline="\n")
        print("wrote", name)
