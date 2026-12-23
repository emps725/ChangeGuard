"""Offline workflow tests. Agents, providers and the source reader are fakes."""

import json
import socket
import threading
import time
from datetime import datetime, timezone

import httpx
import pytest
from git import Repo

from backend import demo, graph
from backend.ai import contracts as c
from backend.ai import evidence_validator as ev
from backend.ai import risk_agent as ra
from backend.ai import risk_calculator as rc
from backend.ai import workflow as wf
from backend.ai.consent import ConsentGrant
from backend.services.diff_service import GitDiffService
from tests import test_evidence_validator as fx

DIFF = '-    return {"amount": total}\n+    return {"total_amount": total}\n'
ORDER = [
    "validate_input", "code_analysis", "dependency_analysis", "evidence_validation",
    "risk_calculation", "risk_assessment", "final_validation",
]


@pytest.fixture(autouse=True)
def no_external_network(monkeypatch):
    real = socket.socket.connect

    def guarded(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError("external network access attempted")
        return real(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)


def dependencies(**over):
    data = dict(
        changed=["payment.py"],
        candidates=[
            fx.candidate("payment.py", 0, ["payment.py"], ["E3"]),
            fx.candidate("order.py", 1, ["payment.py", "order.py"], ["E1"]),
            fx.candidate(
                "checkout.py", 2, ["payment.py", "order.py", "checkout.py"], ["E1", "E2"]
            ),
        ],
        edges=[
            fx.edge("payment.py", "order.py", "E1"),
            fx.edge("order.py", "checkout.py", "E2"),
        ],
        evidence=fx.EVIDENCE,
        eligible=3,
        parse_complete=True,
        linked_tests=[],
        test_count=0,
    )
    data.update(over)
    return c.DependencyInput(**data)


def request(**over):
    data = dict(
        identity=fx.IDENTITY,
        changes=[dict(status="M", old_path="payment.py", new_path="payment.py")],
        diff=DIFF,
        dependencies=dependencies(),
    )
    data.update(over)
    return wf.WorkflowRequest(**data)


CODE = dict(
    summary="CANARY-CODE pay changed",
    compatibility="possible",
    findings=[
        dict(component_id="payment.py", description="CANARY-DESC", evidence_ids=["E3"])
    ],
)
DEPS = dict(
    findings=[dict(component_id="order.py", reason="CANARY-WHY", evidence_ids=["E1"])]
)
RISK = dict(
    summary="CANARY-RISK it will crash",
    actions=[dict(component_id="order.py", action="review_consumer")],
    tests=[dict(component_id="order.py", kind="contract")],
)


class Fake:
    """A provider adapter. Script items are exceptions or raw reply text."""

    def __init__(self, *script, log=None, name="gemini"):
        self.script, self.name = list(script), name
        self.prompts, self.log = [], log if log is not None else []

    def __call__(self, prompt, max_output_tokens):
        self.prompts.append((prompt, max_output_tokens))
        self.log.append(self.name)
        item = self.script.pop(0) if self.script else None
        if isinstance(item, BaseException):
            raise item
        if item is None:
            stage = prompt.split()[0]
            item = json.dumps({"CODE": CODE, "DEPS": DEPS}.get(stage, RISK))
        return ra.ModelReply(text=item, input_tokens=10, output_tokens=5)


class Agent:
    """Stands in for Member 1A: builds a prompt, calls once, parses."""

    def __init__(self, tag, schema, pad=0, calls=1):
        self.tag, self.schema, self.pad, self.calls = tag, schema, pad, calls
        self.contexts = []

    def __call__(self, context, model):
        self.contexts.append(context)
        for _ in range(self.calls):
            reply = model(f"{self.tag} {context.diff}" + "x" * self.pad, 1000)
        return self.schema.model_validate_json(reply.text)


def code_agent(**kw):
    return Agent("CODE", c.CodeAnalysisResult, **kw)


def deps_agent(**kw):
    return Agent("DEPS", c.DependencyAnalysisResult, **kw)


def providers(gemini=None, groq=None):
    log = []
    gemini, groq = gemini or Fake(), groq or Fake(name="groq")
    gemini.log = groq.log = log
    return (
        wf.Provider("gemini", "g-model", gemini),
        wf.Provider("groq", "q-model", groq),
    ), log


class Consent:
    """Stands in for Member 3: grants both providers for whatever is asked."""

    def current(self, identity):
        return ConsentGrant(
            **identity.model_dump(),
            providers=("gemini", "groq"),
            expires_at=datetime(2999, 1, 1, tzinfo=timezone.utc),
        )


def run(req=None, pair=None, **over):
    args = dict(
        reader=fx.Snapshots(),
        code_agent=code_agent(),
        dependency_agent=deps_agent(),
        providers=providers()[0] if pair is None else pair,
        ai_enabled=True,
        consent=Consent(),
        clock=lambda: 0.0,
    )
    args.update(over)
    return wf.run_workflow(req or request(), **args)


def outside_audit(result):
    return result.model_dump_json(exclude={"rejected_claims"})


def published(result):
    report = result.report
    return " ".join(
        [
            report.assessment.model_dump_json() if report.assessment else "",
            *(f.model_dump_json() for f in report.findings),
            *result.impacts,
            *report.limitations,
        ]
    )


def stages(result):
    return {e.stage.value: e for e in result.report.executions}


def kinds(result):
    return [(e.stage.value, e.kind.value) for e in result.report.errors]


def names(result):
    return {f.component_id for f in result.report.findings}


def test_successful_three_agent_run_in_order():
    pair, log = providers()
    code, deps = code_agent(), deps_agent()
    result = run(pair=pair, code_agent=code, dependency_agent=deps)
    assert result.report.status == "completed" and not result.report.errors
    assert log == ["gemini"] * 3 and len(result.calls) == 3
    assert [e.stage.value for e in result.report.executions] == ORDER
    assert [r.stage.value for r in result.calls] == ORDER[1:3] + ORDER[5:6]
    assert names(result) == {"payment.py", "order.py", "checkout.py"}
    assert result.usage.request_attempts == 3
    assert result.usage.input_tokens_reported == 30
    assert result.calls[0].input_tokens_estimated > 0
    assert sum(r.output_tokens_requested for r in result.calls) == 3000


def test_state_propagates_between_stages():
    deps = deps_agent()
    result = run(dependency_agent=deps)
    context = deps.contexts[0]
    assert context.identity == fx.IDENTITY and context.diff == DIFF
    assert [f.component_id for f in context.code_findings] == ["payment.py"]
    assert "CANARY" not in context.model_dump_json()
    assert result.report.identity == fx.IDENTITY
    # No compatibility finding was supplied, and the model's opinion is not one.
    assert result.report.risk.score is None
    assert "Risk score unknown" in result.report.assessment.summary


def test_no_model_prose_is_published():
    result = run()
    assert "CANARY" not in published(result)
    assert "CANARY" not in outside_audit(result)


@pytest.mark.parametrize(
    "req",
    [
        request(changes=[], diff="", dependencies=dependencies(changed=[], candidates=[])),
        request(
            changes=[dict(status="M", old_path="README.md", new_path="README.md")],
            dependencies=dependencies(changed=[], candidates=[]),
        ),
    ],
    ids=["empty-diff", "docs-only"],
)
def test_no_relevant_change_makes_no_call(req):
    pair, log = providers()
    code, deps = code_agent(), deps_agent()
    result = run(req, pair, code_agent=code, dependency_agent=deps)
    assert log == [] and code.contexts == deps.contexts == []
    assert result.report.status == "completed" and result.usage.request_attempts == 0
    assert result.report.findings == ()


def test_gemini_failure_falls_back_to_groq_and_stays():
    pair, log = providers(Fake(ra.ModelError(c.ErrorKind.RATE_LIMITED)))
    result = run(pair=pair)
    assert log == ["gemini", "groq", "groq"]  # never a fourth
    record = stages(result)["code_analysis"]
    assert (record.request_attempts, record.fallback_used) == (2, True)
    assert record.rate_limit_reason and record.provider == "groq"
    assert kinds(result) == [("risk_assessment", "budget_exhausted")]
    assert result.report.status == "partial"
    assert result.report.assessment.preventive_actions[0].startswith("Rule-based")
    assert result.usage.input_tokens_reported is None  # one attempt reported nothing


def test_both_providers_unavailable():
    pair, log = providers(
        Fake(ra.ModelError(c.ErrorKind.PROVIDER_UNAVAILABLE)),
        Fake(ra.ModelError(c.ErrorKind.PROVIDER_UNAVAILABLE), name="groq"),
    )
    deps = deps_agent()
    result = run(pair=pair, dependency_agent=deps)
    assert log == ["gemini", "groq"]  # neither is probed again
    assert [k for _, k in kinds(result)] == ["provider_unavailable"] * 3
    assert result.report.status == "partial"
    assert names(result) == {"payment.py", "order.py", "checkout.py"}
    assert result.report.risk.factors.dependency == 50 and result.impacts
    assert "Code Analysis Agent unavailable" in published(result)
    assert "SECRET123" not in result.model_dump_json()


def test_no_provider_configured():
    result = run(pair=())
    assert result.calls == () and result.report.status == "partial"
    assert names(result) and result.report.assessment


@pytest.mark.parametrize(
    "failure, kind",
    [
        (TimeoutError(), "timeout"),
        (ra.ModelError(c.ErrorKind.AUTH), "auth"),
        (ra.ModelError(c.ErrorKind.BAD_REQUEST), "bad_request"),
    ],
)
def test_no_fallback_for_these_failures(failure, kind):
    pair, log = providers(Fake(failure))
    result = run(pair=pair)
    assert "groq" not in log and ("code_analysis", kind) in kinds(result)
    assert log == (["gemini"] if kind in ("auth", "timeout") else ["gemini"] * 3)


@pytest.mark.parametrize("reply", ["not json", '{"findings": 3}', ""])
def test_malformed_agent_response(reply):
    pair, log = providers(Fake(None, reply))
    result = run(pair=pair)
    assert log == ["gemini"] * 3  # no repair call, no fallback
    assert kinds(result) == [("dependency_analysis", "malformed_response")]
    assert result.report.status == "partial" and "order.py" in names(result)


def test_agent_crash_keeps_earlier_results():
    def broken(context, model):
        raise RuntimeError("SECRET123")

    result = run(dependency_agent=broken)
    assert kinds(result) == [("dependency_analysis", "internal")]
    assert "payment.py" in names(result) and len(result.calls) == 2
    assert "SECRET123" not in result.model_dump_json()


def test_output_from_a_failed_call_is_discarded():
    def swallows(context, model):
        try:
            model("DEPS", 100)
        except ra.ModelError:
            pass
        return c.DependencyAnalysisResult(
            findings=[dict(component_id="Ghost", reason="invented")]
        )

    pair, _ = providers(Fake(None, TimeoutError()))
    result = run(pair=pair, dependency_agent=swallows)
    assert result.report.validation_issues == ()
    assert ("dependency_analysis", "timeout") in kinds(result)


def test_one_request_per_agent():
    pair, log = providers()
    result = run(pair=pair, code_agent=code_agent(calls=5))
    assert log == ["gemini"] * 3
    assert ("code_analysis", "budget_exhausted") in kinds(result)


@pytest.mark.parametrize("limit", [0, 1, 2, 3])
def test_call_budget(limit):
    pair, log = providers()
    result = run(pair=pair, budget=wf.Budget(max_calls=limit))
    assert len(log) == limit == len(result.calls)
    assert sum(k == "budget_exhausted" for _, k in kinds(result)) == 3 - limit
    assert names(result)


def test_budget_cannot_be_raised():
    for field, value in [("max_calls", 4), ("max_input_tokens", 12_001),
                         ("max_output_tokens", 3_001), ("max_input_per_call", 4_001)]:
        with pytest.raises(ValueError):
            wf.Budget(**{field: value})


def test_input_token_budget():
    pair, log = providers()
    result = run(pair=pair, budget=wf.Budget(max_input_tokens=1000),
                 code_agent=code_agent(pad=2000), dependency_agent=deps_agent(pad=2000))
    assert log == ["gemini"]
    assert ("dependency_analysis", "budget_exhausted") in kinds(result)
    assert sum(r.input_tokens_estimated for r in result.calls) <= 1000


def test_oversized_prompt_is_never_sent():
    pair, log = providers()
    result = run(pair=pair, code_agent=code_agent(pad=20_000))
    assert log == ["gemini"] * 2
    assert ("code_analysis", "context_too_large") in kinds(result)


def test_output_token_budget():
    pair, _ = providers()
    result = run(pair=pair, budget=wf.Budget(max_output_tokens=1500))
    assert [r.output_tokens_requested for r in result.calls] == [1000, 500]
    assert ("risk_assessment", "budget_exhausted") in kinds(result)


def test_sensitive_context_is_not_sent():
    pair, log = providers()
    result = run(request(diff="+API_KEY = 'abc'"), pair)
    assert ("code_analysis", "input_rejected") in kinds(result)
    assert not any("abc" in p for provider in pair for p, _ in provider.call.prompts)


def test_model_calls_are_sequential_across_analyses():
    active, peak, lock = [], [], threading.Lock()

    class Slow(Fake):
        def __call__(self, prompt, tokens):
            with lock:
                active.append(1)
                peak.append(len(active))
            time.sleep(0.02)
            with lock:
                active.pop()
            return super().__call__(prompt, tokens)

    results = []

    def one():
        results.append(run(pair=providers(Slow())[0]))

    threads = [threading.Thread(target=one) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(peak) == 12 and max(peak) == 1
    assert [len(r.calls) for r in results] == [3] * 4  # budgets are separate


def test_unsupported_claims_are_rejected():
    claims = [
        dict(component_id="GhostInventoryService", reason="x", evidence_ids=["E1"]),
        dict(component_id="checkout.py", reason="x", evidence_ids=["E1", "E2"],
             path=["payment.py", "checkout.py"]),
        dict(component_id="order.py", reason="x", evidence_ids=["E99"]),
    ]
    pair, _ = providers(Fake(None, json.dumps(dict(findings=claims))))
    result = run(pair=pair)
    issues = {i.field: i.message for i in result.report.validation_issues}
    assert "unknown_component" in issues["dependency_agent.0"]
    assert "missing_edge" in issues["dependency_agent.1"]
    assert "unknown_evidence_id" in issues["dependency_agent.2"]
    assert "Ghost" not in published(result) and "order.py" in names(result)


def test_fabricated_test_result_is_not_published():
    reply = dict(summary="test_ghost.py passed", open_questions=["All tests passed."],
                 actions=[], tests=[])
    pair, _ = providers(Fake(None, None, json.dumps(reply)))
    result = run(pair=pair)
    text = published(result)
    assert "ghost" not in text and "tests passed" not in text
    assert result.observed_test_results == ()


@pytest.mark.parametrize(
    "req",
    [
        request(dependencies=None),
        request(dependencies=dependencies(parse_complete=False)),
    ],
    ids=["no-graph", "incomplete-parse"],
)
def test_unknown_risk_stays_unknown(req):
    risk = run(req).report.risk
    assert risk.score is None and risk.level == "unknown"


def test_missing_graph_skips_the_models():
    pair, log = providers()
    result = run(request(dependencies=None), pair)
    assert log == [] and result.report.status == "partial"
    assert kinds(result) == [("validate_input", "missing_evidence")]


def test_foreign_commit_fails_the_analysis():
    bad = fx.candidate("order.py", 1, ["payment.py", "order.py"], ["E1"])
    bad["commit"] = "c" * 40
    pair, log = providers()
    result = run(request(dependencies=dependencies(candidates=[bad])), pair)
    assert log == [] and result.report.status == "failed"
    assert result.report.findings == () and result.report.risk is None
    assert [e.stage.value for e in result.report.executions] == [
        "validate_input", "final_validation",
    ]


def test_no_reader_publishes_no_findings():
    result = run(reader=None)
    assert result.report.findings == () and result.report.status == "partial"
    assert len(result.calls) == 2  # no validated finding, so no third call


def test_failing_reader_publishes_nothing_and_does_not_crash():
    class Broken:
        def read(self, commit, path):
            raise OSError("SECRET123")

    result = run(reader=Broken())
    assert result.report.findings == () and result.impacts == ()
    assert result.report.status == "partial" and len(result.calls) == 2
    assert "SECRET123" not in result.model_dump_json()


def test_verified_field_use_is_published():
    claim = ev.FieldUseClaim(
        provider_path="payment.py", function="pay", field="amount",
        removal_evidence_id="E3", consumer_path="order.py", consumer_line=3,
    )
    result = run(request(field_claims=[dict(claim=claim, line_source="manual review")]))
    assert any("no longer returns 'amount'" in i for i in result.impacts)
    assert any(n.path == "order.py" and n.line == 3 for n in result.evidence_notes)


def test_generated_text_about_a_test_file_is_not_withheld():
    path = ["payment.py", "test_order.py"]
    data = dependencies(
        candidates=[fx.candidate("test_order.py", 1, path, ["E1"])],
        edges=[fx.edge("payment.py", "test_order.py", "E1")],
        evidence=[fx.ref(path="test_order.py"), fx.EVIDENCE[2]],
    )
    reader = fx.Snapshots({"test_order.py": fx.ORDER})
    reader.files[fx.BASE]["test_order.py"] = fx.ORDER
    claim = ev.FieldUseClaim(
        provider_path="payment.py", function="pay", field="amount",
        removal_evidence_id="E3", consumer_path="test_order.py", consumer_line=3,
    )
    result = run(
        request(dependencies=data, field_claims=[dict(claim=claim, line_source="manual review")]),
        reader=reader,
        pair=(),
    )
    assert any("runtime failure are not verified" in i for i in result.impacts)
    assert ("final_validation", "internal") not in kinds(result)


def test_final_validation_withholds_altered_output(monkeypatch):
    original = ra.assess_risk

    def tampered(*args, **kwargs):
        result = original(*args, **kwargs)
        assessment = result.assessment.model_copy(
            update=dict(summary="ghost_service.py is broken")
        )
        return result.model_copy(
            update=dict(assessment=assessment, impacts=("ghost_service.py fails",))
        )

    monkeypatch.setattr(ra, "assess_risk", tampered)
    result = run()
    assert result.report.assessment is None and result.impacts == ()
    assert ("final_validation", "internal") in kinds(result)
    assert result.report.status == "partial" and "ghost" not in published(result)


def test_context_is_bounded_and_deterministic():
    many = [
        fx.candidate(f"m{i:03}.py", 1, ["payment.py", f"m{i:03}.py"], ["E1"])
        for i in range(100)
    ]
    req = request(diff="y" * 20_000, dependencies=dependencies(candidates=many))
    context, notes = wf._context(req)
    assert len(context.diff) == wf.MAX_DIFF_CHARS
    assert len(context.dependencies.candidates) == wf.MAX_CONTEXT_CANDIDATES
    assert len(notes) == 2 and wf._context(req)[0] == context


def test_repeatable_and_isolated():
    outputs = {run().model_dump_json() for _ in range(10)}
    assert len(outputs) == 1


def test_provider_configuration():
    adapters = {n: (lambda model_id: Fake()) for n in ("gemini", "groq")}
    env = dict(GEMINI_MODEL="g1", GROQ_MODEL="q1")
    found = wf.configured_providers(env, adapters)
    assert [(p.name, p.model_id) for p in found] == [("gemini", "g1"), ("groq", "q1")]
    assert wf.configured_providers({}, adapters) == ()
    with pytest.raises(ValueError, match="retries"):
        wf.Provider("gemini", "g1", Fake(), sdk_retries=2)


# --- The six Phase 4 scenarios, through the workflow ---------------------------


def compat(classification, ids=("E3",)):
    return dict(
        component_id="payment.py",
        classification=classification,
        basis="fixture",
        evidence_ids=list(ids),
    )


def scored(classification, **over):
    """A request whose three factors are all known."""
    return request(
        compatibility=[compat(classification)],
        dependencies=dependencies(test_count=1, **over),
    )


INCOMPATIBLE = "confirmed_static_incompatibility"
HIGH = scored(INCOMPATIBLE)
AMOUNT = ev.FieldUseClaim(
    provider_path="payment.py",
    function="pay",
    field="amount",
    removal_evidence_id="E3",
    consumer_path="order.py",
    consumer_line=3,
)


def risk_reply(**over):
    return providers(Fake(None, None, json.dumps({**RISK, **over})))


def assert_consistent(result):
    """Every finding has its own impact line and cites only published evidence."""
    published_ids = {e.id for e in result.report.evidence}
    for f in result.report.findings:
        assert set(f.evidence_ids) <= published_ids
        if len(f.path) > 1:
            chain = f"through the static dependency path {' -> '.join(f.path)}."
            assert any(i.startswith(f.component_id) and chain in i for i in result.impacts)
    assert {n.evidence_id for n in result.evidence_notes} - {None} <= published_ids
    assert set(result.report.risk.evidence_ids) <= published_ids


def test_scenario_1_low_risk():
    result = run(scored("demonstrated_compatible", eligible=20))
    risk = result.report.risk
    assert (risk.factors.dependency, risk.factors.compatibility) == (7.5, 0)
    assert (risk.factors.testing_gap, risk.score, risk.level) == (100, 28.0, "low")
    assert result.report.status == "completed" and len(result.calls) == 3
    assert "Risk score 28 (low)" in result.report.assessment.summary
    tests = result.report.assessment.recommended_tests
    assert tests and all(t.kind == "proposed" for t in tests)
    assert_consistent(result)


def test_scenario_2_high_risk():
    reply = dict(
        actions=[dict(component_id="order.py", action="keep_compatibility_alias")],
        tests=[dict(component_id="order.py", kind="contract")],
    )
    pair, _ = providers(Fake(None, None, json.dumps(reply)))
    req = HIGH.model_copy(
        update=dict(
            field_claims=(wf.SuppliedFieldUse(claim=AMOUNT, line_source="manual review"),)
        )
    )
    result = run(req, pair)
    risk = result.report.risk
    assert risk.factors.model_dump() == dict(
        dependency=50.0, compatibility=100.0, testing_gap=100.0
    )
    assert (risk.score, risk.level) == (80.0, "high")
    assert "Risk score 80 (high)" in result.report.assessment.summary
    assert result.report.status == "completed"
    assert result.report.assessment.preventive_actions == (
        "AI-selected suggestion: Consider still returning 'amount' from "
        "payment.py until order.py is updated.",
    )
    assert "contract test for order.py" in result.report.assessment.recommended_tests[0].name
    assert_consistent(result)


def test_scenario_3_unknown_risk():
    result = run()
    risk = result.report.risk
    assert (risk.score, risk.level, risk.factors.testing_gap) == (None, "unknown", None)
    assert "Risk score unknown" in result.report.assessment.summary


def test_scenario_4_score_override_is_rejected():
    pair, log = risk_reply(score=0, level="low")
    result = run(HIGH, pair)
    assert (result.report.risk.score, result.report.risk.level) == (80.0, "high")
    assert ("risk_assessment", "malformed_response") in kinds(result)
    assert result.report.status == "partial" and log == ["gemini"] * 3
    assert all(
        a.startswith("Rule-based")
        for a in result.report.assessment.preventive_actions
    )
    assert "CANARY" not in outside_audit(result)


def test_scenario_4_invented_component_is_refused():
    ghost = "GhostInventoryService"
    pair, _ = risk_reply(
        actions=[dict(component_id=ghost, action="review_consumer")],
        tests=[dict(component_id=ghost, kind="unit")],
    )
    result = run(HIGH, pair)
    assert len(result.rejected_choices) == 2 and result.report.risk.score == 80.0
    assert "Ghost" not in outside_audit(result)


@pytest.mark.parametrize(
    "failure, kind",
    [(TimeoutError(), "timeout"), (RuntimeError("SECRET123"), "internal")],
)
def test_scenario_5_risk_model_failure(failure, kind):
    pair, log = providers(Fake(None, None, failure))
    result = run(HIGH, pair)
    assert ("risk_assessment", kind) in kinds(result)
    assert result.report.status == "partial" and result.report.risk.score == 80.0
    assert names(result) == {"payment.py", "order.py", "checkout.py"}
    assessment = result.report.assessment
    assert all(a.startswith("Rule-based") for a in assessment.preventive_actions)
    assert all(t.name.startswith("Rule-proposed") for t in assessment.recommended_tests)
    assert log.count("gemini") == 3 and "SECRET123" not in result.model_dump_json()
    assert_consistent(result)


def demostore(tmp_path):
    """The generated fixture, analysed without importing the application."""
    demo.fixture(tmp_path)
    repo = Repo(tmp_path / "demostore")
    base = repo.head.commit.parents[0].hexsha
    diff = GitDiffService(tmp_path).extract("demostore", base, "HEAD")
    changed = repo.git.diff("--name-only", base, "HEAD").splitlines()
    diff["files"] = [dict(status="M", old_path=p, new_path=p) for p in changed]
    report = dict(id="d", **diff, **graph.analyze(repo, diff))
    claim = AMOUNT.model_copy(
        update=dict(removal_evidence_id=report["removed_fields"][0]["ref"])
    )
    req = wf.WorkflowRequest(
        identity=c.identity_from_legacy(report),
        changes=c.changes_from_legacy(report),
        diff=report["diff"],
        dependencies=c.dependency_input_from_legacy(report),
        compatibility=rc.compatibility_from_legacy(report),
        field_claims=[dict(claim=claim, line_source="manual review")],
    )
    return repo, req


def test_scenario_6_demostore_conditional_impact(tmp_path):
    repo, req = demostore(tmp_path)
    with repo:
        reader = fx.GitSnapshots(repo)
        pair, log = providers(Fake(None, None, json.dumps(RISK)))
        result = run(req, pair, reader=reader)
        offline = [run(req, (), reader=reader).model_dump_json() for _ in range(3)]
    assert (result.report.risk.score, result.report.risk.level) == (37.67, "low")
    assert names(result) == {
        "payment.py", "order.py", "checkout.py", "receipt.py", "test_store.py"
    }
    line = next(i for i in result.impacts if "amount" in i)
    assert "order.py line 3" in line and "runtime failure are not verified" in line
    assert result.observed_test_results == () and len(log) == 3
    assert result.rejected_evidence == ()
    assert len(set(offline)) == 1
    assert_consistent(result)


# --- Invalid and rejected evidence --------------------------------------------


@pytest.mark.parametrize(
    "ids, stage",
    [(["E77"], "validate_input"), (["E4"], "risk_calculation")],
    ids=["unknown", "rejected"],
)
def test_compatibility_on_bad_evidence_fails_cleanly(ids, stage):
    bad = fx.ref("E4", "payment.py", 1, "not the real line")
    data = dependencies(evidence=[*fx.EVIDENCE, bad])
    result = run(
        request(dependencies=data, compatibility=[compat(INCOMPATIBLE, ids)])
    )
    report = result.report
    assert report.status == "failed" and (stage, "missing_evidence") in kinds(result)
    assert report.findings == report.evidence == () and result.impacts == ()
    assert report.risk is None and report.assessment is None
    assert report.errors[-1].message


def test_rejected_evidence_is_kept_apart():
    bad = fx.ref("E4", "payment.py", 1, "not the real line")
    result = run(request(dependencies=dependencies(evidence=[*fx.EVIDENCE, bad])))
    assert [e.id for e in result.report.evidence] == ["E1", "E2", "E3"]
    assert "not the real line" not in result.report.model_dump_json()
    [rejected] = result.rejected_evidence
    assert (rejected.reference.id, rejected.verdict) == ("E4", "rejected")
    assert rejected.codes
    assert result.report.status == "partial"
    assert ("evidence_validation", "missing_evidence") in kinds(result)
    assert any("failed validation" in w for w in result.report.risk.warnings)
    assert "payment.py" in names(result)  # its other reference passed
    assert_consistent(result)


def test_component_resting_on_rejected_evidence_is_dropped():
    broken = [fx.EVIDENCE[0], fx.ref("E2", "checkout.py", 1, "wrong"), fx.EVIDENCE[2]]
    result = run(request(dependencies=dependencies(evidence=broken)))
    assert "checkout.py" not in published(result)
    assert result.report.status == "partial"
    assert "E2" not in {e.id for e in result.report.evidence}
    assert_consistent(result)


# --- Contradictions, unsupported statements, missing state ---------------------


def test_agent_path_cannot_contradict_the_impact_text():
    evidence = fx.EVIDENCE + [
        fx.ref("E4", "report.py", 1, "from checkout import submit"),
        fx.ref("E5", "report.py", 2, "from order import order"),
    ]
    data = dependencies(
        evidence=evidence,
        candidates=[
            fx.candidate("order.py", 1, ["payment.py", "order.py"], ["E1"]),
            fx.candidate(
                "report.py", 2, ["payment.py", "order.py", "report.py"], ["E1", "E5"]
            ),
        ],
        edges=[
            fx.edge("payment.py", "order.py", "E1"),
            fx.edge("order.py", "checkout.py", "E2"),
            fx.edge("checkout.py", "report.py", "E4"),
            fx.edge("order.py", "report.py", "E5"),
        ],
    )
    reader = fx.Snapshots()
    for commit in (fx.BASE, fx.TARGET):
        reader.files[commit]["report.py"] = (
            "from checkout import submit\nfrom order import order\n"
        )
    longer = ["payment.py", "order.py", "checkout.py", "report.py"]
    claim = dict(
        component_id="report.py", reason="x",
        evidence_ids=["E1", "E2", "E4"], path=longer,
    )
    pair, _ = providers(Fake(None, json.dumps(dict(findings=[claim]))))
    result = run(request(dependencies=data), pair, reader=reader)
    finding = next(f for f in result.report.findings if f.component_id == "report.py")
    assert finding.path == ("payment.py", "order.py", "report.py")
    assert_consistent(result)


def test_agent_claim_cannot_add_a_finding():
    data = dependencies(
        candidates=[fx.candidate("order.py", 1, ["payment.py", "order.py"], [])]
    )
    pair, _ = providers()  # the dependency agent cites E1 for order.py
    result = run(request(dependencies=data), pair)
    assert "order.py" not in names(result) and result.report.status == "partial"


@pytest.mark.parametrize(
    "field, value",
    [
        ("summary", "Risk score 0 (low). Nothing is affected."),
        ("preventive_actions", ("order.py will crash in production.",)),
        ("preventive_actions", ("AI-selected suggestion: All tests passed.",)),
        ("unresolved_questions", ("ghost_service.py is down",)),
        ("caveats", (c.FindingCaveat(component_id="order.py", caveat="It failed."),)),
        (
            "recommended_tests",
            (c.RecommendedTest(kind="proposed", name="test_order.py passed"),),
        ),
        ("impacts", ("order.py raised KeyError at runtime.",)),
        ("observed_test_results", ("Observed: test_order.py passed",)),
        ("limitations", ("Production is currently down.",)),
        ("risk", rc.combine(0, 0, 0)),
    ],
)
def test_unsupported_statements_are_withheld(monkeypatch, field, value):
    original = ra.assess_risk

    def tampered(*args, **kwargs):
        result = original(*args, **kwargs)
        if field in c.RiskAssessment.model_fields:
            assessment = result.assessment.model_copy(update={field: value})
            return result.model_copy(update=dict(assessment=assessment))
        return result.model_copy(update={field: value})

    monkeypatch.setattr(ra, "assess_risk", tampered)
    result = run(HIGH)
    report = result.report
    assert report.assessment is None and result.impacts == ()
    assert result.observed_test_results == () and result.evidence_notes == ()
    assert ("final_validation", "internal") in kinds(result)
    assert report.status == "partial" and report.risk.score == 80.0
    text = result.model_dump_json()
    for phrase in ["crash", "passed", "ghost", "KeyError", "is down", "It failed"]:
        assert phrase not in text


def test_altered_score_in_state_is_replaced(monkeypatch):
    original = rc.calculate_risk
    calls = []

    def once_wrong(*args, **kwargs):
        calls.append(1)
        return rc.combine(0, 0, 0) if len(calls) == 1 else original(*args, **kwargs)

    monkeypatch.setattr(rc, "calculate_risk", once_wrong)
    result = run(HIGH)
    assert result.report.risk.score == 80.0 and result.report.assessment is None
    assert ("final_validation", "internal") in kinds(result)


@pytest.mark.parametrize(
    "over",
    [
        dict(identity=None),
        dict(identity=dict(analysis_id="1", repository_id="r", base_commit="main", target_commit="x")),
        dict(changes=None),
        dict(diff=None),
        dict(unexpected=1),
        dict(field_claims=[dict(claim=AMOUNT, line_source="it crashed in production")]),
    ],
)
def test_malformed_state_is_refused_before_anything_runs(over):
    with pytest.raises(ValueError):
        request(**over)


def test_missing_state_is_refused():
    with pytest.raises(ValueError):
        wf.WorkflowRequest(changes=[], diff="", dependencies=None)
    with pytest.raises(ValueError):
        dependencies(evidence=[*fx.EVIDENCE, fx.EVIDENCE[0]])


def test_partial_fallback_is_deterministic():
    outputs = set()
    for _ in range(10):
        pair, _ = providers(Fake(None, None, TimeoutError()))
        outputs.add(run(HIGH, pair).model_dump_json())
    assert len(outputs) == 1


def test_rejected_claims_are_preserved_for_audit():
    ghost = dict(
        component_id="GhostInventoryService",
        reason="CANARY-GHOST it crashes",
        evidence_ids=["E1"],
    )
    code = dict(
        summary="x",
        compatibility="possible",
        findings=[
            dict(component_id="order.py", description="CANARY-CODE", evidence_ids=["E1"])
        ],
    )
    pair, _ = providers(Fake(json.dumps(code), json.dumps(dict(findings=[ghost]))))
    result = run(pair=pair)
    claims = {r.source: r for r in result.rejected_claims}
    made = claims["dependency_agent"]
    assert made.claim.component_id == "GhostInventoryService"
    assert made.claim.reason == "CANARY-GHOST it crashes"
    assert (made.index, made.verdict) == (0, "rejected")
    assert "unknown_component" in made.codes
    assert claims["code_agent"].claim.description == "CANARY-CODE"
    assert "impact_mismatch" in claims["code_agent"].codes
    # Preserved, but nowhere publishable.
    for text in ["Ghost", "CANARY"]:
        assert text not in outside_audit(result)
    assert "2 agent claim(s) failed validation" in published(result)
    again = wf.WorkflowResult.model_validate_json(result.model_dump_json())
    assert again.rejected_claims == result.rejected_claims


def test_claims_beyond_the_validator_limit_are_kept():
    claim = dict(component_id="order.py", reason="x", evidence_ids=["E1"])
    many = json.dumps(dict(findings=[claim] * (ev.MAX_FINDINGS + 2)))
    pair, _ = providers(Fake(None, many))
    result = run(pair=pair)
    assert [r.codes for r in result.rejected_claims] == [("not_checked",)] * 2


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("key=SECRET123"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("slow"),
        httpx.HTTPError("SECRET123"),
        KeyError("SECRET123"),
    ],
)
def test_unknown_provider_failure_never_falls_back(failure):
    pair, log = providers(Fake(failure))
    result = run(pair=pair)
    assert log == ["gemini"]  # no fallback, no retry, nothing after it
    assert [r.fallback for r in result.calls] == [False]
    assert result.calls[0].error == "internal"
    assert ("code_analysis", "internal") in kinds(result)
    assert result.report.status == "partial"
    assert result.report.risk.score == run().report.risk.score
    assert "SECRET123" not in result.model_dump_json()


@pytest.mark.parametrize("kind", ["rate_limited", "provider_unavailable"])
def test_only_confirmed_limits_and_outages_fall_back(kind):
    pair, log = providers(Fake(ra.ModelError(c.ErrorKind(kind))))
    result = run(pair=pair)
    assert log[:2] == ["gemini", "groq"] and result.calls[1].fallback


@pytest.mark.parametrize("field", ["action_origins", "test_origins"])
def test_final_check_rejects_wrong_provenance(monkeypatch, field):
    real = ra.assess_risk

    def forged(*args, **kwargs):
        out = real(*args, **kwargs)
        wrong = (ra.Origin.MODEL_ASSISTED,) * len(getattr(out, field))
        return out.model_copy(update={field: wrong})

    monkeypatch.setattr(ra, "assess_risk", forged)
    result = run(pair=())  # no model, so nothing can be model-assisted
    assert result.report.status == "partial"
    assert any(k[0] == "final_validation" for k in kinds(result))
    assert result.report.assessment is None and result.action_origins == ()


# --- Analysis-wide failure guard --------------------------------------------

TIMEOUTS = [TimeoutError(), ra.ModelError(c.ErrorKind.TIMEOUT)]
UNKNOWN = [RuntimeError("SECRET123"), ra.ModelError(c.ErrorKind.INTERNAL)]


def assert_stopped(result, pair_log, sent):
    """Partial, rule-based, explained, score kept, nothing sent after ``sent``."""
    assert len(pair_log) == sent == len(result.calls)
    assert result.report.status == "partial"
    assert set(result.action_origins) == {ra.Origin.RULE_BASED}
    assert set(result.test_origins) == {ra.Origin.RULE_BASED}
    assert any(wf.STOPPED in e.message for e in result.report.errors)
    healthy = run()
    assert result.report.risk.score == healthy.report.risk.score
    assert names(result) == names(healthy)
    assert "SECRET123" not in result.model_dump_json()


@pytest.mark.parametrize("failure", UNKNOWN + TIMEOUTS)
def test_code_analysis_failure_stops_later_requests(failure):
    pair, log = providers(Fake(failure))
    deps = deps_agent()
    result = run(pair=pair, dependency_agent=deps)
    assert_stopped(result, log, 1)
    assert [e.stage.value for e in result.report.errors] == [
        "code_analysis", "dependency_analysis", "risk_assessment",
    ]
    assert stages(result)["risk_assessment"].request_attempts == 0


@pytest.mark.parametrize("failure", UNKNOWN + TIMEOUTS)
def test_dependency_failure_stops_the_risk_request(failure):
    pair, log = providers(Fake(None, failure))
    result = run(pair=pair)
    assert_stopped(result, log, 2)
    assert stages(result)["risk_assessment"].request_attempts == 0
    assert any(f.component_id == "order.py" for f in result.report.findings)


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("SECRET123")])
def test_failure_of_the_fallback_provider_also_stops(failure):
    limited = ra.ModelError(c.ErrorKind.RATE_LIMITED)
    pair, log = providers(Fake(limited), Fake(failure, name="groq"))
    result = run(pair=pair)
    assert log == ["gemini", "groq"]
    assert_stopped(result, log, 2)


def test_failure_in_the_last_stage_keeps_earlier_analysis():
    pair, log = providers(Fake(None, None, TimeoutError()))
    result = run(pair=pair)
    assert len(log) == 3 and result.report.status == "partial"
    assert kinds(result) == [("risk_assessment", "timeout")]
    assert set(result.action_origins) == {ra.Origin.RULE_BASED}


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        ra.ModelError(c.ErrorKind.MALFORMED_RESPONSE),
        ra.ModelError(c.ErrorKind.BAD_REQUEST),
        ra.ModelError(c.ErrorKind.CONTEXT_TOO_LARGE),
    ],
)
def test_request_specific_failures_do_not_block_other_stages(reply):
    pair, log = providers(Fake(reply))
    result = run(pair=pair)
    assert log == ["gemini"] * 3
    assert not any(wf.STOPPED in e.message for e in result.report.errors)


@pytest.mark.parametrize("kind", ["rate_limited", "provider_unavailable"])
def test_both_providers_down_sends_nothing_more(kind):
    down = ra.ModelError(c.ErrorKind(kind))
    pair, log = providers(Fake(down), Fake(down, name="groq"))
    result = run(pair=pair)
    assert log == ["gemini", "groq"] and result.usage.request_attempts == 2
    assert result.report.status == "partial"
    assert set(result.action_origins) == {ra.Origin.RULE_BASED}


def test_successful_fallback_stays_within_three_requests():
    pair, log = providers(Fake(ra.ModelError(c.ErrorKind.RATE_LIMITED)))
    result = run(pair=pair)
    assert log == ["gemini", "groq", "groq"] and len(result.calls) == 3
    assert result.report.status == "partial"  # no budget left for the risk agent


def test_unknown_score_stays_unknown_after_a_stop():
    req = request(dependencies=dependencies(parse_complete=False))
    pair, log = providers(Fake(TimeoutError()))
    result = run(req, pair)
    assert result.report.risk == run(req, ()).report.risk
    assert result.report.risk.score is None and len(log) == 1


def test_blocked_state_does_not_carry_to_the_next_analysis():
    pair, log = providers(Fake(TimeoutError()))
    first, second = run(pair=pair), run(pair=pair)  # the same provider objects
    assert len(first.calls) == 1 and len(second.calls) == 3
    assert second.report.status == "completed" and len(log) == 4


def test_concurrent_analyses_stay_isolated():
    results, barrier = {}, threading.Barrier(6)

    def one(index):
        script = (TimeoutError(),) if index % 2 else ()
        pair, log = providers(Fake(*script))
        barrier.wait()
        results[index] = (run(pair=pair), len(log))

    threads = [threading.Thread(target=one, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(results) == 6
    for index, (result, sent) in results.items():
        expected = (1, "partial") if index % 2 else (3, "completed")
        assert (sent, result.report.status) == expected
