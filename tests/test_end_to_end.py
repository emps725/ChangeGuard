"""Stage 7, offline: a stored analysis record through to the public report.

Real: the Member 1B pipeline, and for the demo repositories the existing
``main.worker`` that writes the record. Mocked: the source reader, the code and
dependency agents, both providers and the consent source. The risk agent is real;
only its model reply is fake. Nothing here calls Gemini or Groq.
"""

import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from backend.ai import consent as cs
from backend.ai import contracts as c
from backend.ai import risk_agent as ra
from backend.ai import service as sv
from backend.ai import workflow as wf
from tests import test_ai_workflow as t
from tests import test_evidence_validator as fx
from tests.ai_fixtures import BASE, TARGET, legacy_report
from tests.test_ai_workflow import no_external_network  # noqa: F401  (autouse)

KEY = "KEYMARKER-stage7"


def record(high=False, **over):
    """A stored record matching the source in ``fx.Snapshots``."""
    nodes = [
        dict(id=name, depth=depth, path=path, refs=refs, commit=TARGET)
        for name, depth, path, refs in (
            ("payment.py", 0, ["payment.py"], ["E3"]),
            ("order.py", 1, ["payment.py", "order.py"], ["E1"]),
            ("checkout.py", 2, ["payment.py", "order.py", "checkout.py"], ["E1", "E2"]),
        )
    ]
    data = legacy_report()
    data.update(
        status="completed",
        provider="static",
        diff=t.DIFF,
        nodes=nodes,
        edges=[
            dict(source=a, target=b, eid=e, kind="import", commit=TARGET)
            for a, b, e in (
                ("payment.py", "order.py", "E1"),
                ("order.py", "checkout.py", "E2"),
            )
        ],
        evidence=[
            {**{k: e[k] for k in ("id", "commit", "path", "snippet")},
             "line": e["start_line"]}
            for e in fx.EVIDENCE
        ],
        eligible=3,
        test_count=1,
        tests=[],
        contracts=[],
        cascades=[],
        removed_fields=[
            dict(file="payment.py", function="pay", field="amount", ref="E3")
        ],
    )
    if high:  # a removed route that a consumer still calls
        data["contracts"] = [
            dict(
                endpoint="GET /pay", issues=["Route removed"], file="payment.py",
                line=1, action="Restore it.",
            )
        ]
        data["cascades"] = [
            dict(path=["GET /pay"], hops=[dict(file="order.py", line=1, reads=[])])
        ]
        data["removed_fields"] = []
    data.update(over)
    return data


EMPTY = dict(
    diff="", files=[], changed=[], nodes=[], edges=[], evidence=[], removed_fields=[]
)


class Grant:
    def __init__(self, **over):
        self.over = over

    def current(self, identity):
        data = dict(
            **identity.model_dump(),
            providers=("gemini", "groq"),
            expires_at=datetime(2999, 1, 1, tzinfo=timezone.utc),
        )
        data.update(self.over)
        return cs.ConsentGrant(**data)


@pytest.fixture
def capture(monkeypatch):
    """Keep the internal result that the adapter does not return."""
    seen = []

    def spy(*args, **kwargs):
        result = wf.run_workflow(*args, **kwargs)
        seen.append(result)
        return result

    monkeypatch.setattr(sv, "run_workflow", spy)
    return seen


def review(data=None, gemini=None, groq=None, consent=None, reader=None, **agents):
    pair, log = t.providers(gemini, groq)
    out = sv.review_record(
        record() if data is None else data,
        reader or fx.Snapshots(),
        consent=Grant() if consent is None else consent,
        providers=pair,
        code_agent=agents.get("code_agent") or t.code_agent(),
        dependency_agent=agents.get("dependency_agent") or t.deps_agent(),
    )
    return out, log


def static(data):
    return sv.review_record(data, fx.Snapshots())


def error(kind, name="gemini"):
    return t.Fake(ra.ModelError(c.ErrorKind(kind)), name=name)


def ghost(context, model):
    model("CODE x", 1000)
    return c.CodeAnalysisResult(
        summary="x",
        compatibility="possible",
        findings=[
            dict(component_id="ghost.py", description="x", evidence_ids=["E1"]),
            dict(component_id="order.py", description="x", evidence_ids=["E9"]),
        ],
    )


GHOST_ADVICE = dict(
    actions=[dict(component_id="ghost.py", action="review_consumer")], tests=[]
)


def changed_source():
    return fx.Snapshots({"checkout.py": "x = 1\n"})


# name: (arguments, expected status, providers called in order)
THREE = ["gemini"] * 3
SCENARIOS = {
    "low_or_medium_conditional": (dict(), "completed", THREE),
    "high_risk": (dict(data=record(high=True)), "completed", THREE),
    "unknown_risk": (dict(data=record(test_count=0)), "completed", THREE),
    "empty_diff": (dict(data=record(**EMPTY)), "completed", []),
    "missing_evidence": (dict(reader=changed_source(), data=record(high=True)), None, THREE),
    "malformed_reply": (dict(gemini=t.Fake("not json")), "partial", THREE),
    "invented_component": (
        dict(
            code_agent=ghost,
            gemini=t.Fake(None, None, json.dumps(GHOST_ADVICE)),
        ),
        "completed", THREE,
    ),
    "rate_limit_fallback": (
        dict(gemini=error("rate_limited")), "partial", ["gemini", "groq", "groq"],
    ),
    "both_unavailable": (
        dict(gemini=error("provider_unavailable"), groq=error("provider_unavailable", "groq")),
        "partial", ["gemini", "groq"],
    ),
    "timeout": (dict(gemini=t.Fake(TimeoutError())), "partial", ["gemini"]),
    "unknown_error": (
        dict(gemini=t.Fake(RuntimeError(KEY))), "partial", ["gemini"],
    ),
    "consent_denied": (
        dict(consent=Grant(revoked=True)), "completed", [],
    ),
    "consent_expired": (
        dict(consent=Grant(expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc))),
        "completed", [],
    ),
    "prompt_over_token_budget": (
        dict(code_agent=t.code_agent(pad=20_000)), "partial", ["gemini", "gemini"],
    ),
    "truncated_diff": (
        dict(data=record(limitations=["Diff truncated."])), "partial", THREE,
    ),
    "oversized_repository": (
        dict(
            data=record(
                status="partial", diff_only=True, nodes=[], edges=[], changed=[],
                evidence=[], removed_fields=[],
            )
        ),
        "partial", [],
    ),
}


def row(name, out, result, log):
    """What happened, in numbers. Used for the progress log."""
    risk = out.report.risk if out.report else None
    return dict(
        scenario=name,
        status=out.status,
        calls=len(log),
        fallbacks=sum(r.fallback for r in result.calls),
        score=risk.score if risk else None,
        level=risk.level.value if risk else None,
        findings=len(out.report.findings) if out.report else 0,
        evidence_ok=len(result.report.evidence),
        evidence_rejected=len(result.rejected_evidence),
        claims_rejected=len(result.rejected_claims),
    )


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario(name, capture):
    arguments, status, called = SCENARIOS[name]
    data = arguments.get("data") or record()
    before = json.dumps(data, sort_keys=True)
    out, log = review(**{**arguments, "data": data})
    (result,) = capture
    assert log == called and len(result.calls) == len(log) <= 3
    assert status is None or out.status == status
    assert sum(r.output_tokens_requested for r in result.calls) <= 3000
    assert sum(r.input_tokens_estimated for r in result.calls) <= 12000
    assert json.dumps(data, sort_keys=True) == before
    text = out.model_dump_json()
    for word in (KEY, "CANARY", "ghost", "api_key"):
        assert word not in text
    # AI may change wording and suggestions, never the score or the findings.
    reader = arguments.get("reader") or fx.Snapshots()
    plain = sv.review_record(data, reader)
    if out.report:
        assert out.report.risk == plain.report.risk
        assert out.report.findings == plain.report.findings
    print(json.dumps(row(name, out, result, log)))


def test_levels_differ_and_unknown_stays_unknown():
    conditional, high = static(record()), static(record(high=True))
    assert high.report.risk.level == "high"
    assert conditional.report.risk.score < high.report.risk.score
    unknown = static(record(test_count=0)).report.risk
    assert unknown.score is None and unknown.level == "unknown"


def test_scenario_details(capture):
    out, _ = review(code_agent=ghost, gemini=t.Fake(None, None, json.dumps(GHOST_ADVICE)))
    assert {x.claim.component_id for x in capture[-1].rejected_claims} == {
        "ghost.py", "order.py",
    }
    assert capture[-1].rejected_choices
    assert {r.origin for r in out.report.recommendations} == {"rule_based"}
    out, _ = review()
    assert {r.origin for r in out.report.recommendations} == {"model_assisted"}
    out, log = review(data=record(**EMPTY))
    assert out.report.findings == () and log == []


def test_missing_evidence_is_never_published(capture):
    out, _ = review(data=record(high=True), reader=changed_source())
    assert out.status != "completed"
    assert {e.reference.id for e in capture[-1].rejected_evidence} == {"E2"}
    assert "E2" not in {e.evidence_id for e in out.report.evidence}


def test_reported_tokens_exhaust_the_budget(capture):
    def huge(prompt, cap):
        return ra.ModelReply(text=json.dumps(t.CODE), input_tokens=20_000)

    out = sv.review_record(
        record(), fx.Snapshots(), consent=Grant(),
        providers=(wf.Provider("gemini", "m", huge),),
        code_agent=t.code_agent(), dependency_agent=t.deps_agent(),
    )
    assert out.status == "partial" and len(capture[-1].calls) == 1


def test_final_check_withholds_forged_text(monkeypatch):
    real = ra.assess_risk

    def forged(*args, **kwargs):
        out = real(*args, **kwargs)
        if kwargs.get("model") is None:
            return out
        text = out.assessment.model_copy(update=dict(summary=KEY))
        return out.model_copy(update=dict(assessment=text))

    monkeypatch.setattr(ra, "assess_risk", forged)
    out, _ = review()
    assert out.status == "partial" and KEY not in out.model_dump_json()
    assert out.report.recommendations == ()


def test_concurrent_analyses():
    results, barrier = {}, threading.Barrier(6)

    def one(index):
        kinds = (None, t.Fake(TimeoutError()), None)
        consent = Grant(revoked=True) if index % 3 == 2 else Grant()
        barrier.wait()
        out, log = review(
            data=record(id=f"job{index}"),
            gemini=t.Fake(TimeoutError()) if index % 3 == 1 else None,
            consent=consent,
        )
        results[index] = (out.status, len(log), out.report.analysis_id)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    expected = {0: ("completed", 3), 1: ("partial", 1), 2: ("completed", 0)}
    assert {i: r[:2] for i, r in results.items()} == {
        i: expected[i % 3] for i in range(6)
    }
    assert all(results[i][2] == f"job{i}" for i in results)


# --- Records written by the existing worker -----------------------------------


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")  # main loads .env
    from backend import main

    monkeypatch.setattr(main, "root", tmp_path)
    monkeypatch.setattr(main.diff_service, "workspace_root", tmp_path)
    monkeypatch.setattr(main.repository_manager, "workspace_root", tmp_path.resolve())
    monkeypatch.setattr(main, "save", lambda r: None)
    opened = []

    def job(repository_id, base, target):
        request = main.Analysis(
            repository_id=repository_id, base_commit=base, target_commit=target
        )
        data = dict(id="job", created=time.time(), **request.model_dump())
        main.worker(request, data)
        assert data["status"] != "failed", data.get("stage")
        repo = main.checkout(repository_id)
        opened.append(repo)
        return data, fx.GitSnapshots(repo)

    def revisions(repository_id):
        with main.checkout(repository_id) as repo:
            return repo.head.commit.parents[0].hexsha, repo.head.commit.hexsha

    yield job, revisions
    for repo in opened:
        repo.close()


def test_b007_on_a_worker_record(worker):
    job, _ = worker
    data, reader = job("demostore", "baseline", "renamed")
    stored = dict(data["risk"])
    out = sv.review_record(data, reader)
    assert out.status == "completed" and data["risk"] == stored
    # B-007 OPEN: both numbers are kept as they are.
    assert (out.report.risk.score, stored["score"]) == (37.67, 48.17)


def test_second_demo_repository_has_an_unknown_score(worker):
    job, revisions = worker
    data, reader = job("servicechain", *revisions("servicechain"))
    out = sv.review_record(data, reader)
    assert out.status == "completed" and out.report.findings
    assert out.report.risk.score is None and data["risk"]["score"] is None
