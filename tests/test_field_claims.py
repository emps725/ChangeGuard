"""Verified field claims: what agents and the stored record may add to a report.

Agents, providers and consent are fakes. No claim here is evidence of data flow
or of a runtime failure, and Member 1A has not approved the claim fields.
"""

import json
import time

import pytest
from pydantic import ValidationError

from backend.ai import contracts as c
from backend.ai import risk_agent as ra
from backend.ai import service as sv
from backend.ai import workflow as wf
from tests import test_ai_workflow as t
from tests import test_consent as tc
from tests import test_evidence_validator as fx
from tests.test_ai_workflow import no_external_network  # noqa: F401  (autouse)

REMOVAL = dict(
    provider_path="payment.py", function="pay", field="amount",
    removal_evidence_id="E3",
)
USE = dict(REMOVAL, consumer_path="order.py", consumer_line=3)


def use(**over):
    return c.FieldUseClaim(**{**USE, **over})


def agents(uses=(), removals=()):
    """The two fake analysis agents, proposing the given claims."""

    def code(context, model):
        out = t.code_agent()(context, model)
        return out.model_copy(update=dict(removed_fields=tuple(removals)))

    def dependency(context, model):
        out = t.deps_agent()(context, model)
        return out.model_copy(update=dict(field_uses=tuple(uses)))

    return dict(code_agent=code, dependency_agent=dependency)


def run(uses=(), removals=(), reader=None, **over):
    return t.run(
        reader=reader or fx.Snapshots(), **agents(uses, removals), **over
    )


def baseline(reader=None):
    return t.run(reader=reader or fx.Snapshots())


def breaks(result):
    return [i for i in result.impacts if i.startswith("Possible break")]


def removals(result):
    return [i for i in result.impacts if "no longer returns" in i and i not in breaks(result)]


def codes(result):
    return {x for r in result.rejected_field_claims for x in r.codes}


def public(result):
    return t_view(result).model_dump_json()


def t_view(result):
    from backend.ai.report_view import public_report

    return public_report(result)


def assert_nothing_moved(result, plain=None):
    plain = plain or baseline()
    assert result.report.risk == plain.report.risk
    assert result.report.findings == plain.report.findings
    assert result.report.status == plain.report.status


def test_a_correct_line_is_accepted_only_as_conditional():
    result = run([use()])
    (text,) = breaks(result)
    assert "order.py line 3 reads 'amount'" in text and "AI agent" in text
    assert "Data flow and runtime failure are not verified" in text
    actions = result.report.assessment.preventive_actions
    assert any("still returning 'amount'" in a for a in actions)
    assert any("Review line 3 of order.py" in a for a in actions)
    assert any(
        "contract test for the read of 'amount'" in x.name
        for x in result.report.assessment.recommended_tests
    )
    assert any((n.path, n.line) == ("order.py", 3) for n in result.evidence_notes)
    assert result.rejected_field_claims == () and result.report.errors == ()
    assert_nothing_moved(result)


@pytest.mark.parametrize(
    "over",
    [
        dict(consumer_line=1),
        dict(consumer_line=99),
        dict(consumer_path="ghost.py"),
        dict(function="ghost"),
        dict(field="total"),
        dict(removal_evidence_id="E9"),
        dict(removal_evidence_id="E1"),
        dict(provider_path="order.py"),
    ],
)
def test_wrong_claims_are_withheld_and_only_counted(over):
    result = run([use(**over)])
    assert breaks(result) == []
    (refused,) = result.rejected_field_claims
    assert refused.source == "dependency_agent" and refused.claim == use(**over)
    said = t_view(result).limitations
    assert "1 AI suggestion(s) could not be verified and are not shown." in said
    assert "ghost" not in public(result)
    assert_nothing_moved(result)


def test_only_a_direct_dependent_may_be_named():
    # checkout.py reads the key too, but reaches payment.py through order.py.
    reader = fx.Snapshots({"checkout.py": "from order import order\n\ny = x['amount']\n"})
    reader.files[fx.BASE]["checkout.py"] = reader.files[fx.TARGET]["checkout.py"]
    result = run([use(consumer_path="checkout.py")], reader=reader)
    assert breaks(result) == []
    assert "consumer_not_direct_dependent" in codes(result)


def test_same_key_on_an_unrelated_object_is_never_called_a_break_for_certain():
    """The check cannot tell the two apart, so the wording must not claim it can."""
    lines = fx.ORDER.split("\n")
    lines[2] = "    return invoice['amount']"
    reader = fx.Snapshots({"order.py": "\n".join(lines)})
    result = run([use()], reader=reader)
    (text,) = breaks(result)
    assert text.startswith("Possible break") and "not verified" in text
    out = public(result)
    assert "will fail" not in out and "confirmed" not in out
    assert result.report.findings == baseline(reader).report.findings


def two_field_reader():
    old = 'def pay(total):\n    return {"amount": total, "tax": 1}\n'
    new = 'def pay(total):\n    return {"total_amount": total}\n'
    reader = fx.Snapshots(
        {"order.py": fx.ORDER + "    a = pay(1)['tax']\n"}
    )
    reader.files[fx.BASE]["payment.py"] = old
    reader.files[fx.TARGET]["payment.py"] = new
    return reader


def test_two_uses_on_one_consumer_are_both_kept():
    reader = two_field_reader()
    line = len(reader.files[fx.TARGET]["order.py"].rstrip("\n").split("\n"))
    evidence = [
        e if e["id"] != "E3" else {**e, "snippet": '    return {"amount": total, "tax": 1}'}
        for e in fx.EVIDENCE
    ]
    request = t.request(dependencies=t.dependencies(evidence=evidence))
    claims = [use(), use(field="tax", consumer_line=line), use()]  # one repeated
    result = run(claims, reader=reader, req=request)
    assert len(breaks(result)) == 2
    tests = [x.name for x in result.report.assessment.recommended_tests]
    assert sum("contract test for the read of" in n for n in tests) == 2
    assert "2 possible field break(s)" in result.report.assessment.summary
    assert result.report.errors == ()
    # The order in which an agent lists them does not matter.
    again = run(claims[::-1], reader=two_field_reader(), req=request)
    assert again.impacts == result.impacts
    assert again.report.assessment == result.report.assessment


@pytest.mark.parametrize(
    "over",
    [
        dict(function="pay(); import os"),
        dict(function="f" * 65),
        dict(function=""),
        dict(field="amount and all tests passed"),
        dict(field="a" * 65),
        dict(removal_evidence_id="3"),
        dict(consumer_line=0),
        dict(consumer_line="3"),
        dict(consumer_path="../order.py"),
        dict(verdict="confirmed"),
    ],
)
def test_malformed_claims_are_refused_by_the_contract(over):
    with pytest.raises(ValidationError):
        use(**over)


def test_an_agent_may_not_flood_claims():
    with pytest.raises(ValidationError):
        c.DependencyAnalysisResult(field_uses=[USE] * 11)
    with pytest.raises(ValidationError):
        c.CodeAnalysisResult(
            summary="x", compatibility="unknown", removed_fields=[REMOVAL] * 11
        )


def test_an_invalid_claim_in_a_reply_discards_that_reply():
    reply = dict(t.DEPS, field_uses=[dict(USE, field="x y")])
    pair, _ = t.providers(t.Fake(None, json.dumps(reply)))
    result = t.run(pair=pair)
    assert breaks(result) == [] and result.report.status == "partial"


class NoConsumerSource(fx.Snapshots):
    def read(self, commit, path):
        if path == "order.py":
            raise OSError("unreadable")
        return super().read(commit, path)


@pytest.mark.parametrize("reader", [NoConsumerSource(), fx.Snapshots({"order.py": None})])
def test_missing_consumer_source_gives_no_claim(reader):
    assert breaks(run([use()], reader=reader)) == []


def test_a_code_agent_removal_claim_states_the_mechanism_only():
    result = run(removals=[c.FieldRemovalClaim(**REMOVAL)])
    (text,) = removals(result)
    assert "no break is claimed" in text and breaks(result) == []
    assert_nothing_moved(result)


@pytest.mark.parametrize("ending", ["denied", "model_failure", "agent_failure"])
def test_no_agent_claim_without_a_successful_authorized_agent(ending):
    over = dict()
    if ending == "denied":
        over["consent"] = tc.Source(None)
        over["now"] = lambda: tc.NOW
    elif ending == "model_failure":
        over["pair"] = t.providers(t.Fake(ra.ModelError(c.ErrorKind.TIMEOUT)))[0]
    fake = agents([use()], [c.FieldRemovalClaim(**REMOVAL)])
    if ending == "agent_failure":

        def broken(context, model):
            raise RuntimeError("boom")

        fake = dict(code_agent=broken, dependency_agent=broken)
    result = t.run(**fake, **over)
    assert breaks(result) == [] and removals(result) == []
    assert result.rejected_field_claims == ()


def forged(edit):
    real = ra.assess_risk

    def assess(*args, **kwargs):
        out = real(*args, **kwargs)
        return edit(out) if kwargs.get("model") is not None else out

    return assess


@pytest.mark.parametrize(
    "edit",
    [
        lambda o: o.model_copy(
            update=dict(impacts=(*o.impacts, "order.py definitely fails."))
        ),
        lambda o: o.model_copy(
            update=dict(impacts=tuple(i.replace("line 3", "line 2") for i in o.impacts))
        ),
        lambda o: o.model_copy(
            update=dict(
                assessment=o.assessment.model_copy(
                    update=dict(
                        preventive_actions=(
                            "Rule-based suggestion: Update ghost.py.",
                            *o.assessment.preventive_actions[1:],
                        )
                    )
                )
            )
        ),
    ],
)
def test_forged_mechanisms_are_withheld(monkeypatch, edit):
    monkeypatch.setattr(ra, "assess_risk", forged(edit))
    result = run([use()])
    assert result.report.status == "partial" and result.report.assessment is None
    assert result.impacts == ()


def test_a_forged_verdict_is_caught_by_reading_the_source_again(monkeypatch):
    def always(identity, claim, evidence, graph, reader, line_source):
        real = ra.check_field_use(identity, claim, evidence, graph, reader)
        return ra.VerifiedFieldUse(
            claim=claim,
            result=real.model_copy(update=dict(verdict="conditional", codes=())),
            line_source=line_source,
        )

    original, calls = ra.verify_field_use, []

    def first_time_only(*args):
        calls.append(1)
        return (always if len(calls) == 1 else original)(*args)

    monkeypatch.setattr(ra, "verify_field_use", first_time_only)
    result = run([use(consumer_line=1)])
    assert result.impacts == () and result.report.assessment is None
    assert any("field_claims" in e.message for e in result.report.errors)


# --- Stored record and the demo repository -----------------------------------


def stored(removed):
    from tests.test_end_to_end import record

    return record(removed_fields=removed)


RECORDED = dict(file="payment.py", function="pay", field="amount", ref="E3")


def test_a_record_removal_appears_with_ai_disabled():
    out = sv.review_record(stored([RECORDED]), fx.Snapshots())
    without = sv.review_record(stored([]), fx.Snapshots())
    assert any("no longer returns 'amount'" in i for i in out.report.impacts)
    assert not any("Possible break" in i for i in out.report.impacts)
    assert out.status == without.status == "completed"
    assert out.report.findings == without.report.findings


@pytest.mark.parametrize(
    "item, sentence, status",
    [
        (dict(RECORDED, field="total"), "could not be verified", "completed"),
        (dict(RECORDED, field="two words"), "could not be read", "completed"),
        # Compatibility cannot be read from this one either, as before.
        (dict(file="payment.py"), "could not be read", "partial"),
    ],
)
def test_an_unproven_record_removal_is_a_limitation_not_a_claim(item, sentence, status):
    out = sv.review_record(stored([item]), fx.Snapshots())
    assert not any("no longer returns" in i for i in out.report.impacts)
    assert any("removed-field record " + sentence in x for x in out.report.limitations)
    assert out.status == status


def test_a_record_removal_without_source_is_not_published():
    out = sv.review_record(stored([RECORDED]), None)
    assert not any("no longer returns" in i for i in out.report.impacts or ())


def test_demo_record_with_a_mocked_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")  # main loads .env
    from backend import main

    monkeypatch.setattr(main, "root", tmp_path)
    monkeypatch.setattr(main.diff_service, "workspace_root", tmp_path)
    monkeypatch.setattr(main.repository_manager, "workspace_root", tmp_path.resolve())
    monkeypatch.setattr(main, "save", lambda r: None)
    request = main.Analysis(
        repository_id="demostore", base_commit="baseline", target_commit="renamed"
    )
    data = dict(id="job", created=time.time(), **request.model_dump())
    main.worker(request, data)
    removed = data["removed_fields"][0]
    claim = c.FieldUseClaim(
        provider_path="payment.py", function="pay", field="amount",
        removal_evidence_id=removed["ref"], consumer_path="order.py", consumer_line=3,
    )

    def code(context, model):
        return c.CodeAnalysisResult(summary="x", compatibility="possible")

    def dependency(context, model):
        model("DEPS", 1000)
        return c.DependencyAnalysisResult(
            field_uses=(claim, claim.model_copy(update=dict(consumer_line=1)))
        )

    with main.checkout("demostore") as repo:
        reader = fx.GitSnapshots(repo)
        plain = sv.review_record(data, reader)
        pair, _ = t.providers()
        out = sv.review_record(
            data, reader, consent=_Live(), providers=pair,
            code_agent=code, dependency_agent=dependency,
        )
    mechanism = [i for i in out.report.impacts if "Possible break" in i]
    assert len(mechanism) == 1 and "order.py line 3" in mechanism[0]
    assert any("no longer returns 'amount'" in i for i in plain.report.impacts)
    assert not any("Possible break" in i for i in plain.report.impacts)
    assert out.report.risk == plain.report.risk
    assert out.report.risk.score == 37.67  # B-007 stays open
    assert out.report.findings == plain.report.findings
    assert out.status == plain.status == "completed"
    assert "1 AI suggestion(s) could not be verified" in " ".join(out.report.limitations)
    print("\nWITHOUT AGENT", json.dumps(plain.report.impacts, indent=1))
    print("WITH AGENT", json.dumps(out.report.impacts, indent=1))
    print("ACTIONS", json.dumps([r.text for r in out.report.recommendations], indent=1))
    print("TESTS", json.dumps([x.name for x in out.report.tests], indent=1))
    print("LIMITS", json.dumps(out.report.limitations, indent=1))


class _Live(tc.Source):
    def current(self, identity):
        return tc.grant(
            identity, expires_at=tc.datetime(2999, 1, 1, tzinfo=tc.timezone.utc)
        )
