"""Run metadata: recorded when known, never filled in when not."""

from itertools import count

from backend.ai import risk_agent as ra
from backend.ai import workflow as wf
from tests import test_ai_workflow as t
from tests.test_ai_workflow import no_external_network  # noqa: F401  (autouse)


class Named(t.Fake):
    def __call__(self, prompt, max_output_tokens):
        reply = super().__call__(prompt, max_output_tokens)
        return reply.model_copy(update=dict(model_id="served-007"))


def test_versions_and_duration_are_recorded():
    ticks = count()
    result = t.run(clock=lambda: next(ticks))
    assert result.workflow_version == wf.WORKFLOW_VERSION == "1"
    assert result.duration_ms >= sum(c.latency_ms for c in result.calls) > 0
    assert result.report.risk.rules_version == "v1"


def test_only_our_own_prompt_has_a_version():
    result = t.run()
    assert [c.prompt_version for c in result.calls] == [None, None, ra.PROMPT_VERSION]
    assert [c.model_id_reported for c in result.calls] == [None] * 3


def test_a_reported_model_is_kept_beside_the_configured_one():
    result = t.run(pair=t.providers(Named())[0])
    assert {(c.model_id, c.model_id_reported) for c in result.calls} == {
        ("g-model", "served-007")
    }


def test_a_static_run_records_no_model_metadata():
    result = t.run(ai_enabled=False, pair=())
    assert result.calls == () and result.duration_ms == 0
    assert result.workflow_version == "1"
