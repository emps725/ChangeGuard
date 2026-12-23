"""Stage 5: authorization of model calls, with fake consent sources and providers.

Real revocation depends on Member 3's consent service and is NOT verified here.
"""

import threading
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

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
KEY = "KEYMARKER-must-stay-private"
MISSING = object()


def grant(identity=fx.IDENTITY, **over):
    data = dict(
        **identity.model_dump(),
        providers=("gemini", "groq"),
        expires_at=NOW + timedelta(hours=1),
    )
    data.update(over)
    return cs.ConsentGrant(**data)


class Source:
    """Scripted consent: one answer per check, the last one repeating."""

    def __init__(self, *answers):
        self.answers, self.checks = list(answers) or [MISSING], 0

    def current(self, identity):
        self.checks += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return grant(identity) if answer is MISSING else answer


def run(consent, pair, **over):
    return t.run(pair=pair, consent=consent, now=lambda: NOW, **over)


def static():
    return t.wf.run_workflow(t.request(), reader=fx.Snapshots())


REFUSED = {
    "none": None,
    "expired": grant(expires_at=NOW - timedelta(seconds=1)),
    "expires_now": grant(expires_at=NOW),
    "revoked": grant(revoked=True),
    "no_providers": grant(providers=()),
    "fallback_only": grant(providers=("groq",)),
    "other_analysis": grant(analysis_id="someone-else"),
    "other_commit": grant(target_commit="c" * 40),
    "wrong_type": {"providers": ["gemini"]},
    "boolean": True,
    "unvalidated": grant().model_copy(update=dict(revoked="no")),
}


@pytest.mark.parametrize("answer", REFUSED.values(), ids=REFUSED)
def test_refused_authorization_sends_nothing(answer):
    pair, log = t.providers()
    result = run(Source(answer), pair)
    assert log == [] and result.calls == ()
    assert result.report.status == "completed" and result.report.errors == ()
    assert wf.NOT_AUTHORIZED in result.report.limitations
    assert set(result.action_origins) == {ra.Origin.RULE_BASED}
    assert result.report.risk == static().report.risk


def test_disabled_by_default_even_with_providers_and_keys(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    for over in (dict(), dict(ai_enabled=True)):  # no consent source
        pair, log = t.providers()
        result = wf.run_workflow(
            t.request(),
            reader=fx.Snapshots(),
            providers=pair,
            code_agent=t.code_agent(),
            dependency_agent=t.deps_agent(),
            **over,
        ) if over else wf.run_workflow(t.request(), reader=fx.Snapshots())
        assert log == [] and result.calls == ()
        assert result.report.status == "completed"


def test_consent_alone_does_not_enable_ai():
    with pytest.raises(ValueError):
        wf.run_workflow(
            t.request(),
            reader=fx.Snapshots(),
            providers=t.providers()[0],
            consent=Source(),
        )


def test_valid_authorization_allows_calls_and_is_rechecked_each_time():
    pair, log = t.providers()
    source = Source()
    result = run(source, pair)
    assert log == ["gemini"] * 3 and source.checks == 3
    assert result.report.status == "completed"
    assert set(result.action_origins) == {ra.Origin.MODEL_ASSISTED}


@pytest.mark.parametrize(
    "withdrawn",
    [None, grant(revoked=True), grant(expires_at=NOW - timedelta(1))],
    ids=["removed", "revoked", "expired"],
)
@pytest.mark.parametrize("after", [1, 2])
def test_withdrawal_stops_later_requests(after, withdrawn):
    pair, log = t.providers()
    source = Source(*[MISSING] * after, withdrawn, MISSING)  # a re-grant after
    result = run(source, pair)
    assert len(log) == after and source.checks == after + 1  # stays refused
    assert result.report.status == "completed" and result.report.errors == ()
    assert wf.NOT_AUTHORIZED in result.report.limitations
    assert result.report.risk == static().report.risk


def test_expiry_is_read_from_the_clock_at_each_request():
    times = iter([NOW, NOW + timedelta(hours=2)])
    pair, log = t.providers()
    result = t.run(pair=pair, consent=Source(), now=lambda: next(times))
    assert len(log) == 1 and wf.NOT_AUTHORIZED in result.report.limitations


@pytest.mark.parametrize(
    "answers",
    [
        (MISSING, None),  # withdrawn before the fallback
        (grant(providers=("gemini",)),),  # fallback never covered
    ],
    ids=["withdrawn", "not_listed"],
)
def test_fallback_needs_the_same_authorization(answers):
    limited = ra.ModelError(c.ErrorKind.RATE_LIMITED)
    pair, log = t.providers(t.Fake(limited))
    result = run(Source(*answers), pair)
    assert log == ["gemini"] and len(result.calls) == 1
    assert result.report.status == "partial"  # a sent request did fail
    assert ("code_analysis", "rate_limited") in t.kinds(result)
    assert wf.NOT_AUTHORIZED in result.report.limitations


def test_authorized_fallback_stays_within_three_requests():
    limited = ra.ModelError(c.ErrorKind.RATE_LIMITED)
    pair, log = t.providers(t.Fake(limited))
    source = Source()
    result = run(source, pair)
    assert log == ["gemini", "groq", "groq"] and source.checks == 3
    assert result.usage.request_attempts == 3


@pytest.mark.parametrize("answers", [(OSError(KEY),), (MISSING, OSError(KEY))])
def test_unreadable_consent_sends_nothing_more_and_is_partial(answers):
    pair, log = t.providers()
    result = run(Source(*answers), pair)
    assert len(log) == len(answers) - 1
    assert result.report.status == "partial"
    assert any(wf.UNCONFIRMED in e.message for e in result.report.errors)
    assert KEY not in result.model_dump_json()


def test_unknown_provider_error_still_stops_everything():
    pair, log = t.providers(t.Fake(RuntimeError(KEY)))
    result = run(Source(), pair)
    assert log == ["gemini"] and result.report.status == "partial"
    assert any(wf.STOPPED in e.message for e in result.report.errors)


def test_empty_diff_makes_no_call_and_no_check():
    pair, log = t.providers()
    source = Source()
    request = t.request(changes=[], diff="", dependencies=None)
    result = t.run(request, pair, consent=source, now=lambda: NOW)
    assert log == [] and source.checks == 0 and result.calls == ()


def test_withdrawal_while_waiting_for_the_slot_is_seen():
    """Consent is read after the wait for the process-wide slot, not before."""
    pair, log = t.providers()
    state = dict(answer=MISSING)

    class Live:
        def current(self, identity):
            return grant(identity) if state["answer"] is MISSING else None

    holder = []
    wf._MODEL_SLOT.acquire()
    try:
        thread = threading.Thread(target=lambda: holder.append(run(Live(), pair)))
        thread.start()
        thread.join(0.5)
        state["answer"] = None
    finally:
        wf._MODEL_SLOT.release()
    thread.join(30)
    assert log == [] and holder[0].calls == ()


def test_concurrent_analyses_are_isolated():
    results, barrier = {}, threading.Barrier(6)

    def one(index):
        pair, log = t.providers()
        barrier.wait()
        answer = None if index % 2 else MISSING
        results[index] = (run(Source(answer), pair), len(log))

    threads = [threading.Thread(target=one, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(results) == 6
    for index, (result, sent) in results.items():
        assert sent == (0 if index % 2 else 3) == len(result.calls)


# --- Through the backend-facing adapter --------------------------------------


def record(**over):
    data = legacy_report()
    data.update(
        status="completed", diff=t.DIFF, contracts=[], cascades=[],
        removed_fields=[], tests=[], provider="static",
    )
    changed = dict(id="E2", commit=TARGET, path="payment.py", line=1, snippet="x = 1")
    data["evidence"].append(changed)
    data.update(over)
    return data


class Reader:
    def read(self, commit, path):
        if path == "payment.py":
            return "x = 0\n" if commit == BASE else "x = 1\n"
        return "from payment import pay\n" if path == "order.py" else None


IDENTITY = c.AnalysisIdentity(
    analysis_id="analysis1",
    repository_id="demostore",
    base_commit=BASE,
    target_commit=TARGET,
)


def review(data, source, **over):
    pair, log = t.providers()
    args = dict(
        consent=source, providers=pair, code_agent=t.code_agent(),
        dependency_agent=t.deps_agent(),
    )
    args.update(over)
    return sv.review_record(data, Reader(), **args), log


def live(**over):
    far = datetime(2999, 1, 1, tzinfo=timezone.utc)
    return Source(grant(IDENTITY, expires_at=far, **over))


def test_adapter_uses_ai_only_with_every_authorization_input():
    out, log = review(record(), live())
    assert len(log) == 3 and out.status == "completed"
    assert "disabled" not in " ".join(out.report.limitations)
    for missing in ("consent", "providers", "code_agent", "dependency_agent"):
        absent = () if missing == "providers" else None
        out, log = review(record(), live(), **{missing: absent})
        assert log == [] and out.status == "completed", missing
        assert any("disabled" in x for x in out.report.limitations)


@pytest.mark.parametrize(
    "over",
    [dict(provider="gemini"), dict(provider="ollama/x"), dict(agents=[{"name": "a"}])],
)
def test_adapter_never_adds_calls_to_a_legacy_ai_run(over):
    out, log = review(record(**over), live())
    assert log == [] and out.status == "completed"
    assert any("already used an AI model" in x for x in out.report.limitations)


def test_adapter_reports_refusal_without_calls():
    out, log = review(record(), Source(None))
    assert log == [] and (out.status, out.reason) == ("completed", None)
    assert any("not authorized" in x for x in out.report.limitations)


def test_public_report_has_no_credentials_or_audit_data(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    pair, _ = t.providers(t.Fake(None, ra.ModelError(c.ErrorKind.AUTH)))
    out, _ = review(record(), live(), providers=pair)
    text = out.model_dump_json()
    assert out.status == "partial"
    for word in (KEY, "CANARY", "rejected", "consent", "expires_at", "g-model"):
        assert word not in text


def test_scores_do_not_depend_on_authorization():
    allowed, _ = review(record(), live())
    refused, _ = review(record(), Source(None))
    assert allowed.report.risk == refused.report.risk
