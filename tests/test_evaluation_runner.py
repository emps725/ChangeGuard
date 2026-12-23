"""Runner behaviour with synthetic scenarios and scripted models only.

Passing shows the plumbing and arithmetic work. It says nothing about which
method predicts better.
"""

import ast
import csv
import json
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.ai import risk_agent as ra
from backend.ai.evaluation import manifest as mf
from backend.ai.evaluation import methods as md
from backend.ai.evaluation import runner as rn
from tests import test_ai_workflow as t
from tests import test_consent as tc
from tests import test_evidence_validator as fx
from tests.test_ai_workflow import no_external_network  # noqa: F401  (autouse)

FOLDER = Path(__file__).parent / "evaluation_scenarios"
DEV = mf.load_manifest(FOLDER / "synthetic_development.json", mf.Split.DEVELOPMENT)
HELD = mf.load_manifest(FOLDER / "synthetic_held_out.json", mf.Split.HELD_OUT)
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Snapshots(fx.Snapshots):
    def __init__(self, scenario):
        super().__init__()
        self.files = {
            scenario.base_commit: self.files[fx.BASE],
            scenario.target_commit: self.files[fx.TARGET],
        }


def load(scenario):
    text = t.request().model_dump_json()
    text = text.replace(fx.TARGET, scenario.target_commit)
    text = text.replace(fx.BASE, scenario.base_commit)
    request = t.wf.WorkflowRequest.model_validate_json(text)
    return md.ScenarioInputs(request, Snapshots(scenario))


def ai(*script, consent=None):
    pair = t.providers(t.Fake(*script), t.Fake(*script, name="groq"))[0]
    return md.AI(pair, consent or t.Consent(), clock=lambda: 0.0)


def llm(names=("order.py",), seen=None):
    """Stands in for Member 1A's single-LLM agent."""

    def agent(context, model):
        if seen is not None:
            seen.append(context)
        model(f"LLM {context.diff}", 500)
        return md.SingleLLMResult(impacted_components=names)

    return agent


def all_methods(**over):
    args = dict(seen=None, names=("order.py", "ghost.py", "payment.py"))
    args.update(over)
    agents = (t.code_agent(), t.deps_agent())
    return [
        md.single_llm(md.MethodId.LLM_DIFF, llm(**args), ai(), mock=True),
        md.graph_only(),
        md.single_llm(md.MethodId.LLM_DIFF_GRAPH, llm(**args), ai(), mock=True),
        md.multi_agent(*agents, ai(), mock=True, prompt_version="scripted-1"),
        md.without_validator(*agents, ai(), mock=True),
    ]


def run(methods=None, manifest=DEV, **over):
    ticks = count()
    args = dict(
        split=manifest.split,
        run_id="test",
        now=lambda: NOW,
        clock=lambda: next(ticks) / 1000,
    )
    args.update(over)
    loader = args.pop("load", load)
    return rn.evaluate(manifest, methods or all_methods(), loader, **args)


def by_method(records):
    return {s.method_id: s for s in rn.summarise(records)}


def rows(records, method_id):
    return [r for r in records if r.method_id == method_id]


def test_all_five_methods_run_and_are_labelled():
    records = run()
    assert len(records) == 15 and all(r.synthetic for r in records)
    assert {r.mock_model for r in rows(records, md.MethodId.GRAPH_ONLY)} == {False}
    for r in records:
        assert (r.status, r.errors) == ("completed", ())
        assert r.analysis_id == "1"
        ran_workflow = r.method_id == md.MethodId.MULTI_AGENT
        assert r.rules_version == ("v1" if ran_workflow else None)
        assert r.workflow_version == ("1" if ran_workflow else None)
        assert r.manifest_fingerprint == DEV.fingerprint() and r.latency_ms == 1.0


def test_hand_computed_summary_for_the_graph_baseline():
    s = by_method(run())[md.MethodId.GRAPH_ONLY]
    assert (s.runs, s.scored_runs, s.runs_without_ground_truth) == (3, 2, 1)
    assert (s.tp, s.fp, s.fn) == (2, 2, 0)
    assert (s.micro_precision, s.micro_recall) == (0.5, 1.0)
    assert s.micro_f1 == pytest.approx(2 / 3)
    assert (s.macro_precision, s.macro_precision_runs) == (0.5, 2)
    assert (s.macro_recall, s.macro_recall_runs) == (1.0, 1)
    assert s.macro_f1 == 0.5 and s.unsupported_finding_rate == 0
    assert s.model_requests == 0 and s.input_tokens_reported is None
    assert s.rejected_claim_rate is None and s.unknown_risk_rate is None


def test_unsupported_predictions_are_judged_the_same_way_for_every_method():
    records = run()
    for method_id in (md.MethodId.LLM_DIFF, md.MethodId.LLM_DIFF_GRAPH):
        first = rows(records, method_id)[0]
        assert first.predicted == ("ghost.py", "order.py")  # changed file removed
        assert first.unsupported == ("ghost.py",)
        assert (first.counts.tp, first.counts.fp, first.counts.fn) == (1, 1, 1)
        assert by_method(records)[method_id].unsupported_finding_rate == 0.5


def test_only_method_c_receives_the_graph():
    for method_id, given in [
        (md.MethodId.LLM_DIFF, False),
        (md.MethodId.LLM_DIFF_GRAPH, True),
    ]:
        seen = []
        run([md.single_llm(method_id, llm(seen=seen), ai(), mock=True)])
        assert seen and all((x.graph is not None) == given for x in seen)


def test_multi_agent_reports_calls_tokens_claims_and_unknown_scores():
    s = by_method(run())[md.MethodId.MULTI_AGENT]
    assert s.model_requests == 9 and s.input_tokens_reported == 90
    assert s.output_tokens_reported == 45 and s.input_tokens_estimated > 0
    assert s.unknown_risk_rate == 1.0 and s.rejected_claim_rate == 0
    record = rows(run(), md.MethodId.MULTI_AGENT)[0]
    assert record.claims_checked == 2 and record.prompt_version == "scripted-1"
    assert record.calls[0].model_id == "g-model"


def test_calls_keep_stage_prompt_version_and_fallback():
    records = run()
    calls = rows(records, md.MethodId.MULTI_AGENT)[0].calls
    assert [(c.stage, c.prompt_version) for c in calls] == [
        ("code_analysis", None),
        ("dependency_analysis", None),
        ("risk_assessment", "risk-1"),
    ]
    assert {(c.fallback, c.latency_ms, c.model_id_reported) for c in calls} == {
        (False, 0, None)
    }
    single = rows(records, md.MethodId.LLM_DIFF)[0].calls
    assert [c.stage for c in single] == [None]
    assert by_method(records)[md.MethodId.MULTI_AGENT].fallback_requests == 0


def test_a_fallback_is_recorded():
    down = ra.ModelError(t.c.ErrorKind.RATE_LIMITED)
    method = md.single_llm(md.MethodId.LLM_DIFF, llm(), ai(down), mock=True)
    first = run([method])[0]
    assert [c.fallback for c in first.calls] == [False, True]
    assert first.calls[0].error == "rate_limited"


def invented(context, model):
    model("DEPS x", 1000)
    return t.c.DependencyAnalysisResult(
        findings=[dict(component_id="ghost.py", reason="r", evidence_ids=["E1"])]
    )


def test_the_ablation_shows_what_validation_removes():
    records = run(
        [
            md.multi_agent(t.code_agent(), invented, ai(), mock=True),
            md.without_validator(t.code_agent(), invented, ai(), mock=True),
        ]
    )
    checked = rows(records, md.MethodId.MULTI_AGENT)[0]
    unchecked = rows(records, md.MethodId.NO_VALIDATOR)[0]
    assert "ghost.py" not in checked.predicted and checked.claims_rejected == 1
    assert "ghost.py" in unchecked.predicted
    assert unchecked.unsupported == ("ghost.py",) and unchecked.claims_rejected is None


def test_the_production_review_path_cannot_reach_the_harness():
    ai_folder = Path(rn.__file__).parents[1]
    for path in [*ai_folder.glob("*.py"), *ai_folder.parent.glob("*.py")]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported = [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                imported = [a.name for a in node.names]
            else:
                continue
            assert not any("evaluation" in name for name in imported), path.name
    assert not hasattr(md.MethodOutput, "report")
    assert "report" not in md.MethodOutput.model_fields


@pytest.mark.parametrize(
    "failure, kind", [(TimeoutError(), "timeout"), (RuntimeError("SECRET"), None)]
)
def test_provider_failures_are_classified_and_not_scored_as_misses(failure, kind):
    method = md.single_llm(md.MethodId.LLM_DIFF, llm(), ai(*[failure] * 3), mock=True)
    records = run([method])
    for r in records:
        assert r.status == "failed" and r.predicted is None and r.counts is None
        assert r.errors and "SECRET" not in r.model_dump_json()
        assert kind is None or r.errors == (kind,)
    s = by_method(records)[md.MethodId.LLM_DIFF]
    assert s.failed_rate == 1 and s.tp is None and s.micro_recall is None
    assert s.recall_counting_failures_as_missed == 0
    assert s.unsupported_finding_rate is None and s.input_tokens_reported is None


def test_partial_analyses_are_counted():
    def broken(context, model):
        raise ra.ModelError(t.c.ErrorKind.TIMEOUT)

    records = run([md.multi_agent(t.code_agent(), broken, ai(), mock=True)])
    s = by_method(records)[md.MethodId.MULTI_AGENT]
    assert s.partial_rate == 1 and s.failed_rate == 0 and s.scored_runs == 2


@pytest.mark.parametrize("build", [md.multi_agent, md.without_validator])
def test_without_consent_an_ai_method_is_not_measured(build):
    denied = ai(consent=tc.Source(None))
    records = run([build(t.code_agent(), t.deps_agent(), denied, mock=True)])
    for r in records:
        assert r.status == "failed" and r.predicted is None and r.calls == ()


def test_a_single_llm_without_consent_makes_no_request():
    denied = ai(consent=tc.Source(None))
    method = md.single_llm(md.MethodId.LLM_DIFF, llm(), denied, mock=True)
    for r in run([method]):
        assert r.status == "failed" and r.predicted is None and r.calls == ()


def test_unloadable_and_mismatched_scenarios_fail_without_numbers():
    def missing(scenario):
        raise OSError("gone")

    def wrong(scenario):
        return load(DEV.scenarios[0])

    records = run([md.graph_only()], load=missing)
    assert {r.errors for r in records} == {("input_unavailable",)}
    assert all(r.latency_ms is None and r.calls is None for r in records)
    s = by_method(records)[md.MethodId.GRAPH_ONLY]
    assert s.median_latency_ms is None and s.model_requests is None
    mismatched = run([md.graph_only()], load=wrong)
    assert [r.errors for r in mismatched] == [(), ("input_mismatch",), ("input_mismatch",)]


def test_no_ground_truth_at_all_gives_no_scores():
    manifest = DEV.model_copy(update=dict(scenarios=(DEV.scenarios[2],)))
    s = by_method(run([md.graph_only()], manifest))[md.MethodId.GRAPH_ONLY]
    assert s.scored_runs == 0 and s.tp is None and s.micro_f1 is None
    assert s.recall_counting_failures_as_missed is None


def test_held_out_data_cannot_be_used_by_accident():
    with pytest.raises(ValueError, match="allow_held_out"):
        run([md.graph_only()], HELD)
    with pytest.raises(ValueError, match="requested split"):
        run([md.graph_only()], HELD, split=mf.Split.DEVELOPMENT)
    with pytest.raises(ValueError, match="got held_out"):
        mf.load_manifest(FOLDER / "synthetic_held_out.json", mf.Split.DEVELOPMENT)
    held = run([md.graph_only()], HELD, allow_held_out=True)
    with pytest.raises(ValueError, match="cannot be combined"):
        rn.summarise(run([md.graph_only()]) + held)
    with pytest.raises(ValueError, match="twice"):
        rn.summarise(held + held)


def test_manifests_refuse_mixing_and_bad_labels():
    mf.check_separation([DEV, HELD])
    data = json.loads(HELD.model_dump_json())
    data["scenarios"][0]["scenario_id"] = "syn-dev-01"
    with pytest.raises(ValueError, match="both development and held-out"):
        mf.check_separation([DEV, mf.Manifest.model_validate(data)])
    base = json.loads(DEV.model_dump_json())
    for edit in [
        lambda d: d["scenarios"][0].update(split="held_out"),
        lambda d: d["scenarios"].append(d["scenarios"][0]),
        lambda d: d["scenarios"][0].update(target_commit="main"),
        lambda d: d["scenarios"][0].update(impacted_components=["payment.py"]),
        lambda d: d["scenarios"][0].update(ground_truth_source=None),
        lambda d: d.update(schema_version="2"),
    ]:
        changed = json.loads(json.dumps(base))
        edit(changed)
        with pytest.raises(ValidationError):
            mf.Manifest.model_validate(changed)


def test_output_files_regenerate_identically(tmp_path):
    for name in ("one", "two"):
        rn.write_results(tmp_path / name, run())
    for file in ("results.json", "records.csv", "summary.csv"):
        assert (tmp_path / "one" / file).read_bytes() == (
            tmp_path / "two" / file
        ).read_bytes()
    with open(tmp_path / "one" / "records.csv", encoding="utf-8", newline="") as f:
        table = list(csv.DictReader(f))
    assert len(table) == 15
    unlabelled = [r for r in table if r["scenario_id"] == "syn-dev-03"]
    assert all(r["ground_truth"] == r["precision"] == r["counts"] == "" for r in unlabelled)
    data = json.loads((tmp_path / "one" / "results.json").read_text("utf-8"))
    assert len(data["summary"]) == 5 and data["records"][0]["run_timestamp"]
