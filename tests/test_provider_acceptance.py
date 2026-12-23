"""Stage 3 acceptance tests, offline. See ``tests/provider_contract.py``.

``stub`` runs exercise the test double and the Member 1B workflow. ``real`` runs
are skipped until Member 1A's adapters are supplied, and are then NOT verified.
"""

import json
import socket
import threading
from functools import partial

import httpx
import pytest

from backend.ai import report_view as rv
from backend.ai import workflow as wf
from tests import provider_contract as pc
from tests import test_ai_workflow as t

KINDS = ("stub", "real")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No network, no name lookup and no ambient credentials."""

    def blocked(*args, **kwargs):
        raise AssertionError("external network access attempted")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(name, "DECOY-must-not-be-sent")


@pytest.mark.parametrize("check", pc.CHECKS, ids=lambda f: f.__name__)
@pytest.mark.parametrize("provider", pc.PROVIDERS)
@pytest.mark.parametrize("kind", KINDS)
def test_adapter(kind, provider, check):
    check(pc.load(kind), provider)


@pytest.mark.parametrize(
    "flaw,check",
    [
        ("retries", pc.statuses),
        ("redirects", pc.redirects_not_followed),
        ("key_in_url", pc.success),
        ("key_in_url", pc.key_never_logged),
        ("raw_timeout", pc.timeouts),
        ("no_cap", pc.success),
        ("no_deadline", pc.total_deadline),
    ],
)
def test_the_checks_catch_a_broken_adapter(flaw, check):
    with pytest.raises(AssertionError):
        check(partial(pc.stub_factory, flaw=flaw), "gemini")


# --- Through the workflow, over one fake network ----------------------------


def replies(**scripts):
    """Per provider, a list of responders used in order; then normal answers."""
    scripts = {k: list(v) for k, v in scripts.items()}

    def respond(request):
        provider = "gemini" if "x-goog-api-key" in request.headers else "groq"
        if scripts.get(provider):
            return scripts[provider].pop(0)(request)
        dialect = pc.DIALECTS[provider]
        stage = dialect.prompt(json.loads(request.content)).split()[0]
        text = json.dumps({"CODE": t.CODE, "DEPS": t.DEPS}.get(stage, t.RISK))
        return httpx.Response(200, json=dialect.body(text))

    return respond


def providers(kind, wire):
    factory = pc.load(kind)
    return tuple(
        wf.Provider(name, f"{name}-model", pc.adapter(factory, name, wire))
        for name in pc.PROVIDERS
    )


def analyse(kind, wire, **over):
    return t.run(pair=providers(kind, wire), **over)


def sent_to(wire):
    return ["gemini" if "x-goog-api-key" in r.headers else "groq" for r in wire.requests]


def caps(wire):
    return [
        pc.DIALECTS[name].cap(json.loads(r.content))
        for name, r in zip(sent_to(wire), wire.requests)
    ]


@pytest.fixture(params=KINDS)
def kind(request):
    pc.load(request.param)  # skips here when real adapters are absent
    return request.param


def test_normal_analysis_is_three_accounted_requests(kind):
    wire = pc.Wire(replies())
    result = analyse(kind, wire)
    assert result.report.status == "completed"
    assert sent_to(wire) == ["gemini"] * 3 and len(result.calls) == 3
    assert wire.peak == 1
    assert [r.model_id for r in result.calls] == ["gemini-model"] * 3
    assert result.usage.input_tokens_reported == 33
    assert [r.output_tokens_reported for r in result.calls] == [7, 7, 7]
    assert all(0 < cap <= 1000 for cap in caps(wire)) and sum(caps(wire)) <= 3000


@pytest.mark.parametrize("status", [429, 503])
def test_fallback_is_counted_and_bounded(kind, status):
    wire = pc.Wire(replies(gemini=[pc.answering(status)]))
    result = analyse(kind, wire)
    assert sent_to(wire) == ["gemini", "groq", "groq"]
    assert [r.fallback for r in result.calls] == [False, True, True]
    assert result.calls[0].error and result.calls[0].input_tokens_estimated > 0
    assert result.usage.request_attempts == len(wire.requests) == 3


def test_both_providers_down_is_two_requests(kind):
    down = [pc.answering(503)]
    wire = pc.Wire(replies(gemini=down, groq=down))
    result = analyse(kind, wire)
    assert sent_to(wire) == ["gemini", "groq"]
    assert result.report.status == "partial" and result.usage.request_attempts == 2


@pytest.mark.parametrize(
    "failure,sent",
    [
        (pc.answering(401), 1),
        (pc.answering(400), 3),
        (pc.answering(504), 1),
        (pc.raising(httpx.ReadTimeout("slow")), 1),
        (pc.raising(RuntimeError("boom")), 1),
    ],
    ids=["auth", "bad_request", "deadline", "timeout", "unknown"],
)
def test_no_fallback(kind, failure, sent):
    wire = pc.Wire(replies(gemini=[failure]))
    result = analyse(kind, wire)
    assert sent_to(wire) == ["gemini"] * sent and len(result.calls) == sent
    assert result.report.status == "partial"


def test_an_agent_cannot_send_twice(kind):
    wire = pc.Wire(replies())
    result = analyse(kind, wire, code_agent=t.code_agent(calls=2))
    stages = [r.stage.value for r in result.calls]
    assert stages.count("code_analysis") == 1  # the second use is refused unsent
    assert len(wire.requests) == len(stages) <= 3


def test_reported_tokens_count_against_the_budget(kind):
    def huge(request):
        text = json.dumps(t.CODE)
        return httpx.Response(200, json=pc.Gemini.body(text, tokens_in=20_000))

    wire = pc.Wire(replies(gemini=[huge]))
    result = analyse(kind, wire)
    assert len(wire.requests) == 1 and result.report.status == "partial"
    assert "budget_exhausted" in result.model_dump_json()


def test_requests_stay_sequential_across_analyses(kind):
    def slow(request):
        threading.Event().wait(0.02)
        return replies()(request)

    wire = pc.Wire(slow)
    made = providers(kind, wire)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(t.run(pair=made)))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(results) == 4 and len(wire.requests) == 12 and wire.peak == 1


@pytest.mark.parametrize("status", [200, 401, 429, 500])
def test_no_key_in_any_output(kind, status, caplog):
    caplog.set_level(1)
    failure = [pc.answering(status, {"error": {"message": pc.KEY}})]
    wire = pc.Wire(replies(gemini=failure if status != 200 else []))
    result = analyse(kind, wire)
    public = rv.public_report(result).model_dump_json()
    for text in (result.model_dump_json(), public, caplog.text):
        assert pc.KEY not in text and "DECOY" not in text
    for request in wire.requests:
        assert "DECOY" not in str(request.headers) + str(request.url)
