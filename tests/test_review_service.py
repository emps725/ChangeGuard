"""Offline tests for the backend-facing review adapter. Records are mocks, or the
existing graph's output on the generated demo repository."""

import copy
import os
import subprocess
import sys

import pytest
from git import Repo

from backend import demo, graph
from backend.ai import service as sv
from backend.ai import workflow as wf
from backend.services.diff_service import GitDiffService
from tests import test_evidence_validator as fx
from tests.ai_fixtures import legacy_report
from tests.test_ai_workflow import Consent, no_external_network  # noqa: F401

MARK = "LEAKMARKER"


@pytest.fixture(scope="module")
def demostore(tmp_path_factory):
    """A real record from the current graph code; only the job fields are mocked."""
    root = tmp_path_factory.mktemp("review")
    demo.fixture(root)
    repo = Repo(root / "demostore")
    base = repo.head.commit.parents[0].hexsha
    diff = GitDiffService(root).extract("demostore", base, "HEAD")
    changed = repo.git.diff("--name-only", base, "HEAD").splitlines()
    diff["files"] = [dict(status="M", old_path=p, new_path=p) for p in changed]
    record = dict(id="d", status="completed", **diff, **graph.analyze(repo, diff))
    yield record, fx.GitSnapshots(repo)
    repo.close()


class Reader:
    def __init__(self, result="x = 1\n"):
        self.result = result

    def read(self, commit, path):
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def empty(**over):
    record = legacy_report()
    record.update(
        status="completed", diff="", files=[], changed=[], nodes=[], edges=[],
        evidence=[], contracts=[], cascades=[], removed_fields=[], tests=[],
    )
    record.update(over)
    return record


def copied(demostore, **over):
    record, reader = demostore
    return {**copy.deepcopy(record), **over}, reader


def limitations(result):
    return " ".join(result.report.limitations)


def test_static_review_is_completed_with_ai_disabled(demostore):
    record, reader = copied(demostore)
    out = sv.review_record(record, reader)
    assert (out.status, out.reason, out.message) == ("completed", None, None)
    assert out.report.status == "completed" and out.report.messages == ()
    assert (out.report.risk.score, out.report.risk.level) == (37.67, "low")
    assert len(out.report.findings) == 5
    assert "AI assistance is disabled" in limitations(out)
    assert {r.origin for r in out.report.recommendations} == {"rule_based"}


def test_no_model_request_and_no_credentials(demostore, monkeypatch):
    for name in list(os.environ):
        if name.endswith("_API_KEY") or name.endswith("_MODEL"):
            monkeypatch.delenv(name)

    def forbidden(*args, **kwargs):
        raise AssertionError("a model request was attempted")

    monkeypatch.setattr(wf.ModelGateway, "_request", forbidden)
    monkeypatch.setattr(wf.ModelGateway, "for_stage", forbidden)
    assert sv.review_record(*copied(demostore)).status == "completed"


def test_record_is_not_changed_and_runs_are_identical(demostore):
    record, reader = copied(demostore)
    before = copy.deepcopy(record)
    outputs = {sv.review_record(record, reader).model_dump_json() for _ in range(3)}
    assert record == before and len(outputs) == 1


def test_no_graph_code_or_env_loader_is_needed(demostore, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("graph processing was started")

    monkeypatch.setattr(graph, "analyze", forbidden)
    monkeypatch.setattr(graph, "snapshot", forbidden)
    assert sv.review_record(*copied(demostore)).status == "completed"
    probe = (
        "import sys, backend.ai.service\n"
        "bad = ('backend.main', 'backend.agents', 'backend.graph',"
        " 'backend.cascade', 'backend.javascript', 'dotenv')\n"
        "print(sorted(m for m in bad if m in sys.modules))"
    )
    found = subprocess.run(
        [sys.executable, "-B", "-c", probe], capture_output=True, text=True,
        check=True,
    )
    assert found.stdout.strip() == "[]"


def test_partial_record_stays_partial(demostore):
    out = sv.review_record(*copied(demostore, status="partial"))
    assert (out.status, out.reason) == ("partial", "incomplete")
    assert out.report.status == "partial" and out.report.findings


@pytest.mark.parametrize(
    "over,phrase",
    [
        (dict(linked=["other"]), "Linked repositories"),
        (dict(contracts=[{"nonsense": 1}]), "Compatibility could not be assessed"),
    ],
)
def test_missing_information_shows_in_the_status(demostore, over, phrase):
    out = sv.review_record(*copied(demostore, **over))
    assert out.status == "partial" and phrase in limitations(out)


def test_incomplete_parsing_is_partial_and_score_stays_unknown(demostore):
    record, reader = copied(demostore, parse_complete=False)
    out = sv.review_record(record, reader)
    assert out.status == "partial"
    assert out.report.risk.score is None and out.report.risk.level == "unknown"
    assert out.report.risk.unknown_factors


UNREADABLE = [None, OSError(MARK), TimeoutError(MARK)]


@pytest.mark.parametrize("result", UNREADABLE)
def test_unverifiable_compatibility_fails_the_review(demostore, result):
    """The fixture's removed field cites evidence that then cannot be checked."""
    record, _ = copied(demostore)
    for reader in (Reader(result), None):
        out = sv.review_record(record, reader)
        assert (out.status, out.reason) == ("failed", "review_failed")
        assert out.report.findings == () and out.report.evidence == ()
        assert MARK not in out.model_dump_json()


@pytest.mark.parametrize("result", UNREADABLE)
def test_unreadable_source_without_compatibility_is_partial(demostore, result):
    record, _ = copied(demostore, removed_fields=[], contracts=[])
    for reader in (Reader(result), None):
        out = sv.review_record(record, reader)
        assert (out.status, out.reason) == ("partial", "incomplete")
        assert out.report.findings == () and out.report.evidence == ()
        assert "Source snapshots could not be read" in limitations(out)
        assert MARK not in out.model_dump_json()


def test_missing_graph_and_oversized_repository(demostore):
    record, reader = copied(demostore)
    del record["nodes"]
    oversized = copied(demostore, diff_only=True, status="partial")[0]
    for item in (record, oversized):
        out = sv.review_record(item, reader)
        assert out.status == "partial" and out.report.findings == ()
        assert out.report.risk.score is None


@pytest.mark.parametrize("reader", [Reader(), None])
def test_empty_changes_are_completed_and_not_called_safe(reader):
    out = sv.review_record(empty(), reader)
    assert out.status == "completed" and out.report.findings == ()
    assert "does not show the change is safe" in limitations(out)


@pytest.mark.parametrize(
    "record,reason",
    [
        (empty(status="pending"), "not_finished"),
        (empty(status="running"), "not_finished"),
        (empty(status="failed", error=MARK, stage=MARK), "analysis_failed"),
        (empty(base_commit=MARK), "malformed_record"),
        ({}, "malformed_record"),
        (None, "malformed_record"),
        ([MARK], "malformed_record"),
    ],
)
def test_refused_records_fail_safely(record, reason):
    out = sv.review_record(record, Reader())
    assert (out.status, out.reason, out.report) == ("failed", reason, None)
    assert out.message and MARK not in out.model_dump_json()


@pytest.mark.parametrize("target", ["request_from_record", "run_workflow", "public_report"])
def test_nothing_is_raised_across_the_boundary(monkeypatch, target, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError(f"api_key={MARK}")

    monkeypatch.setattr(sv, target, broken)
    out = sv.review_record(empty(), Reader())
    assert (out.status, out.reason, out.report) == ("failed", "internal_error", None)
    assert MARK not in out.model_dump_json() + caplog.text


def test_failed_workflow_is_reported_without_findings(demostore):
    record, reader = copied(demostore)
    record["removed_fields"] = [
        dict(file="payment.py", function="pay", field="amount", ref="E999")
    ]
    out = sv.review_record(record, reader)
    assert (out.status, out.reason) == ("failed", "review_failed")
    assert out.report.status == "failed" and out.report.findings == ()


def test_rejected_evidence_and_diagnostics_stay_inside(demostore):
    record, reader = copied(demostore)
    record["evidence"][0]["snippet"] = MARK  # no longer matches the source
    record["limitations"].append(f"secret={MARK}")
    out = sv.review_record(record, reader)
    text = out.model_dump_json()
    assert out.status == "partial" and MARK not in text
    for word in ("rejected", "executions", "calls", "prompt", "provider"):
        assert word not in text.lower()


def test_score_is_the_workflows_own(demostore):
    record, reader = copied(demostore)
    out = sv.review_record(record, reader)
    offline = wf.run_workflow(
        sv.request_from_record(record, reader).request,
        reader=reader,
        ai_enabled=False,
    )
    assert out.report.risk.score == offline.report.risk.score


def test_disabled_mode_is_explicit_in_the_workflow(demostore):
    record, reader = copied(demostore)
    request = sv.request_from_record(record, reader).request
    result = wf.run_workflow(request, reader=reader, ai_enabled=False)
    assert result.report.status == "completed" and result.calls == ()
    assert result.report.errors == () and wf.AI_DISABLED in result.report.limitations
    skipped = [e.stage.value for e in result.report.executions if e.status == "skipped"]
    assert skipped == ["code_analysis", "dependency_analysis"]
    with pytest.raises(ValueError):
        wf.run_workflow(
            request,
            reader=reader,
            providers=(wf.Provider("gemini", "m", lambda *a: None),),
        )
    with pytest.raises(ValueError):  # enabled and consented, but no agents
        wf.run_workflow(request, reader=reader, ai_enabled=True, consent=Consent())
